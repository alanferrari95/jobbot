"""The quick search (`jobbot search`): CV reading, the form, the plan, the filters and a whole offline run."""

from __future__ import annotations

import csv
import json
from datetime import date
from pathlib import Path

import pytest
import yaml

from jobbot import cvread, search
from jobbot.config import REPO
from jobbot.places import find_places, text_language
from jobbot.sources import Job

CV = """Ana Gómez
Senior Data Analyst · Business Intelligence Analyst
ana@example.com · Lisbon, Portugal · linkedin.com/in/example

SUMMARY
Data analyst with years of experience turning business data into dashboards with SQL, Python and Looker.

EXPERIENCE
Senior Data Analyst | Shop Co. | Mar 2022 – Present | Lisbon
• Built the sales dashboards in Looker used by 80 people across the company.
BI Analyst | Retail Group | 2019 – 2022
• Maintained Power BI reports and SQL models on Snowflake for finance.

EDUCATION
BSc Economics, University of Lisbon, 2014 – 2018

LANGUAGES
Portuguese (native), English (fluent)
"""


def write_cv(folder: Path, text: str = CV, prefs: dict | None = None) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "cv.txt").write_text(text, encoding="utf-8")
    if prefs is not None:
        (folder / "preferences.yaml").write_text(yaml.safe_dump(prefs), encoding="utf-8")
    return folder


def test_places_in_free_text_locations():
    assert find_places("Remote - US") == ({"United States"}, set())
    assert find_places("Berlin, Germany (hybrid)")[0] == {"Germany"}
    assert find_places("Barberton, OH")[0] == {"United States"}
    assert find_places("Bangalore, IN")[0] == {"India"}  # not Indiana
    assert find_places("LATAM")[1] == {"latam"}
    assert find_places("Remote (Anywhere in the World)")[1] == {"worldwide"}
    assert find_places("Anywhere in the U.S.") == ({"United States"}, set())
    assert find_places("USA - Any Location (Remote)") == ({"United States"}, set())
    assert find_places("São Paulo")[0] == {"Brazil"}
    assert find_places("Not specified") == (set(), set())


def test_language_of_a_text():
    assert text_language("Wir suchen eine erfahrene Person für unser Team und die Arbeit mit den Daten " * 5) == "german"
    assert text_language("We are looking for an engineer to join our team and work with the data " * 5) == "english"
    assert text_language("short") is None


def test_cv_facts_from_text():
    f = cvread.facts(CV, today=date(2026, 12, 1))
    assert f.roles[:2] == ["Senior Data Analyst", "Business Intelligence Analyst"]
    assert (f.country, f.city) == ("Portugal", "Lisbon")
    assert {"portuguese", "english"} <= f.languages
    assert f.years == 7  # 2019, not the 2014 university years


def test_spanish_cv_roles_and_company_names():
    text = ("Mariana López\nContadora Pública\nGuadalajara, Jalisco, México\n\nEXPERIENCIA\n"
            "Contadora Senior | Grupo del Bajío | 2021 – actualidad\nAuxiliar Contable | Despacho Contable Pérez | 2019 – 2021\n")
    f = cvread.facts(text, today=date(2026, 12, 1))
    assert "Contadora Pública" in f.roles and "Auxiliar Contable" in f.roles
    assert not any("Despacho" in r for r in f.roles)
    assert f.country == "Mexico"


def test_reads_pdf_and_docx(tmp_path):
    import pymupdf
    from docx import Document
    pdf = tmp_path / "cv.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((50, 72), "Data Analyst\n" + "Built dashboards with SQL and Python for sales.\n" * 5)
    doc.save(pdf)
    assert "Data Analyst" in cvread.read_text(pdf)
    d = Document()
    d.add_paragraph("Frontend Developer")
    d.save(tmp_path / "cv.docx")
    assert "Frontend Developer" in cvread.read_text(tmp_path / "cv.docx")


def test_scanned_pdf_and_missing_cv_say_what_to_do(tmp_path):
    import pymupdf
    doc = pymupdf.open()
    doc.new_page()
    doc.save(tmp_path / "scan.pdf")
    with pytest.raises(cvread.CVError, match="scanned"):
        cvread.read_text(tmp_path / "scan.pdf")
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(search.SearchError, match="No CV found"):
        search.run(empty, use_index=False, use_boards=False, log=lambda m: None)


def test_the_shipped_form_is_valid_and_empty():
    p = search.load_prefs(REPO / "my-search" / "preferences.yaml")
    assert (p.location, p.work_mode, p.regions, p.roles, p.languages, p.min_salary, p.warnings) == (
        None, [], [], [], [], None, [])


def test_form_answers_are_read_leniently(tmp_path):
    f = tmp_path / "preferences.yaml"
    f.write_text("location: Madrid, Spain\nwork_mode: Híbrido, remoto, rocket\nregions: europe, United States\n"
                 "roles: Frontend Developer, React Developer\nlanguages: no\nmin_salary_usd_year: 4000\n", encoding="utf-8")
    p = search.load_prefs(f)
    assert p.location == "Madrid, Spain"
    assert p.work_mode == ["hybrid", "remote"]
    assert p.regions == ["europe", "United States"]
    assert p.roles == ["Frontend Developer", "React Developer"]
    assert p.min_salary == 48000  # 4000 read as monthly
    assert any("rocket" in w for w in p.warnings) and any("languages" in w for w in p.warnings)
    f.write_text("location: [unclosed\n", encoding="utf-8")
    assert search.load_prefs(f).warnings  # broken YAML: a warning, not a crash


def test_plan_prefers_form_over_cv():
    cv = cvread.facts(CV, today=date(2026, 12, 1))
    plan = search.build_plan(cv, search.Prefs(location="Madrid, Spain", work_mode=["hybrid"], regions=["europe"],
                                              roles=["Data Analyst"]))
    assert (plan.country, plan.city, plan.roles, plan.modes) == ("Spain", "Madrid", ["Data Analyst"], {"hybrid"})
    assert "europe" in plan.region_keys and "Germany" in plan.countries

    plan = search.build_plan(cv, search.Prefs())  # nothing answered: CV facts, remote only
    assert (plan.country, plan.modes) == ("Portugal", {"remote"})
    assert plan.region_keys == {"worldwide", "europe"} and plan.countries == {"Portugal"}

    nowhere = cvread.facts("Data Analyst\nSQL and dashboards " * 20)
    plan = search.build_plan(nowhere, search.Prefs(work_mode=["onsite"]))
    assert plan.modes == {"remote"} and any("location" in n for n in plan.notes)


def test_title_matcher():
    m = search.Matcher(["Senior Data Analyst", "Machine Learning Engineer"], {"python"})
    assert m.score("Data Analyst II") >= 1
    assert m.score("ML Engineer") >= 1
    assert m.score("Python Developer") == 0.9      # job word + a skill from the CV
    assert m.score("Mechanical Engineer") == 0.5   # job word only
    assert m.score("Account Executive") == 0
    assert m.score("Product Manager") == 0


def test_board_queries_add_the_english_job_word():
    assert search.board_queries(["Machine Learning Engineer", "Senior Data Scientist"]) == [
        "Machine Learning Engineer", "Data Scientist"]
    assert search.board_queries(["Contadora Pública"]) == ["Contadora Pública", "accountant"]
    assert search.board_queries(["Desarrollador Frontend"]) == ["Desarrollador Frontend", "frontend developer"]


def _plan(**kw) -> search.Plan:
    base = dict(roles=["Data Analyst"], roles_from="", country="Argentina", city="Rosario", location_from="",
                modes={"remote"}, region_keys={"worldwide", "latam"}, countries={"Argentina"},
                languages={"english", "spanish"}, years=6, min_salary=None)
    return search.Plan(**(base | kw))


def test_place_fit():
    p = _plan()
    assert search.place_fit("remote", "Remote - Worldwide", p) == "ok"
    assert search.place_fit("remote", "Remote (LATAM)", p) == "ok"
    assert search.place_fit("remote", "Remote - Americas", p) == "ok"
    assert search.place_fit("remote", "Remote - US", p) is None
    assert search.place_fit("remote", "Remote", p) == "unclear"
    assert search.place_fit("office", "Rosario, Argentina", p) is None  # office not wanted
    p = _plan(modes={"remote", "hybrid"})
    assert search.place_fit("hybrid", "Rosario, Santa Fe", p) == "ok"
    assert search.place_fit("hybrid", "Buenos Aires", p) is None


def test_eligibility_language_and_seniority():
    p = _plan()
    assert search.eligibility_problem("You must be based in the United States.", p)
    assert search.eligibility_problem("Applicants must be authorized to work in any LATAM country.", p) is None
    assert search.eligibility_problem("Requires an active security clearance.", p)
    assert search.language_problem("Data Analyst (m/w/d)", "", p)
    assert search.language_problem("Data Analyst", "Fluent German is required.", p)
    assert search.language_problem("Data Analyst", "Fluent Spanish is required.", p) is None
    assert search.seniority_ok("Data Analyst Intern", None, 6)
    assert search.seniority_ok("Junior Data Analyst", None, 6)
    assert search.seniority_ok("Senior Data Analyst", None, 6) is None
    assert search.seniority_ok("Senior Data Analyst", None, 1)


def _job(title, location, description, source="greenhouse", remote=True, company="Co", **extra) -> Job:
    return Job(source=source, company=company, title=title, location=location, url=f"https://x/{company}/{location}",
               apply_url="", description=description, external_id=title[:8], remote=remote, extra=extra)


def test_whole_run_offline(tmp_path, monkeypatch):
    folder = write_cv(tmp_path / "my-search", prefs={"roles": "Data Analyst", "location": "Lisbon, Portugal",
                                                     "work_mode": "remote, hybrid"})
    desc = ("You will build dashboards with SQL, Python and Looker for the sales team. "
            "You will maintain Power BI reports and SQL models on Snowflake. ") * 3
    index = [[
        {"title": "Data Analyst", "company": "Good", "location": "Remote - Europe", "url": "https://boards.greenhouse.io/good/jobs/1",
         "ats": "Greenhouse", "remote": True},
        {"title": "Data Analyst", "company": "Local", "location": "Lisbon, Portugal", "url": "https://jobs.lever.co/local/1",
         "ats": "Lever", "workplaceType": "Hybrid"},
        {"title": "Data Analyst", "company": "UsOnly", "location": "Remote - US", "url": "https://u", "ats": "Greenhouse",
         "remote": True},
        {"title": "Data Analyst", "company": "Big", "location": "Remote - Europe", "url": "https://wd/1", "ats": "Workday"},
        {"title": "Account Executive", "company": "Sales", "location": "Remote", "url": "https://s", "ats": "Greenhouse"},
    ]]
    monkeypatch.setattr(search, "_index_chunks", lambda: iter(index))
    details = {
        "Good": _job("Data Analyst", "Remote - Europe", desc, company="Good"),
        "Local": _job("Data Analyst", "Lisbon, Portugal", desc, source="lever", remote=False, company="Local"),
    }
    monkeypatch.setattr("jobbot.atsindex._detail", lambda rec: details.get(rec["company"]))
    monkeypatch.setattr(search, "board_jobs", lambda plan, log=print: [
        _job("Data Analyst", "Remote (Anywhere in the World)", "Wir suchen eine Person für unser Team und die Arbeit mit "
             "den Daten und der Analyse in der Firma " * 4, source="remotive", company="Board"),  # German: dropped
    ])
    out = search.run(folder, log=lambda m: None)
    page = out.read_text(encoding="utf-8")
    rows = list(csv.DictReader(open(folder / "results.csv", encoding="utf-8")))
    checked = {r["location"] for r in rows if r["list"] == "checked"}
    assert checked == {"Remote - Europe", "Lisbon, Portugal"}
    assert [r["source"] for r in rows if r["list"] == "title only"] == ["Workday"]
    assert "Remote - US" not in page and "Account Executive" not in page
    assert "posting written in German: 1" in page
    assert all(r["new"] == "yes" for r in rows)
    search.run(folder, log=lambda m: None)  # second run: nothing is new any more
    rows = list(csv.DictReader(open(folder / "results.csv", encoding="utf-8")))
    assert not any(r["new"] for r in rows)
    assert len(json.loads((folder / ".seen.json").read_text(encoding="utf-8"))) == 3


def test_index_is_kept_until_it_changes(tmp_path, monkeypatch):
    import gzip

    from jobbot import atsindex
    state = {"stamp": "2026-12-12T08:00:00Z", "downloads": 0}
    payload = gzip.compress(json.dumps([{"title": "Data Analyst"}]).encode())

    class Reply:
        def __init__(self, data=None, content=b""):
            self.data, self.content = data, content

        def json(self):
            return self.data

        def raise_for_status(self):
            pass

    def fake_get(url, **kw):
        if url.endswith("jobs_manifest.json"):
            return Reply({"chunks": ["jobs_0.json.gz"], "last_updated": state["stamp"]})
        state["downloads"] += 1
        return Reply(content=payload)

    monkeypatch.setattr(atsindex.requests, "get", fake_get)
    assert atsindex.load_index() == [{"title": "Data Analyst"}]
    assert atsindex.load_index() == [{"title": "Data Analyst"}]
    assert state["downloads"] == 1  # the second run read the copy on disk
    state["stamp"] = "2026-12-13T08:00:00Z"
    atsindex.load_index()
    assert state["downloads"] == 2
    assert [p.name for p in (tmp_path / "home" / ".cache" / "job-index").iterdir()] == ["2026-12-13T08-00-00Z"]
