"""UAT harness: loads the sample delivery once and records pass/fail evidence for every UAT case."""
import csv
import datetime as dt
import shutil

import pytest

from common.config import DATA, OUT
from p3_bfa_pack.onboarding import make_sample
from p3_bfa_pack.onboarding.pipeline import run_onboarding

SAMPLE = DATA / "freddie_sample"
EVIDENCE = OUT / "uat" / "uat_results.csv"
_results = {}


@pytest.fixture(scope="session")
def sample_files():
    if not (SAMPLE / "perf_2025Q1.txt").exists():
        make_sample.main()
    return SAMPLE / "orig_2025Q1.txt", SAMPLE / "perf_2025Q1.txt"


@pytest.fixture(scope="session")
def loaded(sample_files, tmp_path_factory):
    db = tmp_path_factory.mktemp("uat") / "uat.duckdb"
    con = run_onboarding(*sample_files, period="2026-11", db_path=db)
    yield con
    con.close()


@pytest.fixture()
def workdir(tmp_path, sample_files):
    """A private copy of the delivery that a test can damage."""
    for f in sample_files:
        shutil.copy(f, tmp_path / f.name)
    return tmp_path


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    rep = outcome.get_result()
    if rep.when == "call" and item.name.startswith("test_uat_"):
        case = "UAT-" + item.name.split("_")[2]
        _results[case] = (case, (item.function.__doc__ or "").strip().split("\n")[0], rep.outcome.upper(),
                          dt.datetime.now().strftime("%Y-%m-%d %H:%M"), item.nodeid)


def pytest_sessionfinish(session):
    if _results:
        EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
        with EVIDENCE.open("w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["uat_id", "title", "result", "executed_at", "automated_test"])
            w.writerows(v for _, v in sorted(_results.items()))
