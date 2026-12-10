"""Benchmark scoped Flask reads against synthetic cases on a disposable demo database."""

import argparse
from statistics import median, quantiles
from time import perf_counter

from app import DEMO_MODE, app, get_db, transaction


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=int, default=500)
    parser.add_argument("--samples", type=int, default=25)
    args = parser.parse_args()
    if not DEMO_MODE or not 1 <= args.cases <= 5000 or not 5 <= args.samples <= 100:
        parser.error("use a disposable demo database, 1–5000 cases, and 5–100 samples")
    with app.app_context(), transaction() as cur:
        cur.execute("SELECT issue_id FROM issues WHERE issue_code='DEMO-101'")
        if not cur.fetchone():
            parser.error("run flask --app app seed-demo first")
        cur.execute("DELETE FROM issues WHERE issue_code LIKE 'BENCH-%%'")
        cur.executemany(
            """INSERT INTO issues (issue_code,citizen_id,title,description,category_id,ward_id,ward_source,
                                   department_id,latitude,longitude,sla_due_at)
               SELECT %s,citizen_id,title,'Synthetic benchmark row.',category_id,ward_id,'simulated',
                      department_id,latitude,longitude,sla_due_at FROM issues WHERE issue_code='DEMO-101'""",
            [(f"BENCH-{index}",) for index in range(args.cases)],
        )
    try:
        client = app.test_client()
        assert client.post("/api/demo/session", json={"role": "supervisor"}).status_code == 200
        for endpoint in ("queue-version", "issues", "dashboard-kpis", "insights?group=day", "audit"):
            url = "/api/staff/" + endpoint
            client.get(url).close()
            timings = []
            for _ in range(args.samples):
                start = perf_counter()
                response = client.get(url)
                assert response.status_code == 200
                response.get_data()
                timings.append((perf_counter() - start) * 1000)
                response.close()
            print(f"{endpoint:23} n={args.samples} rows={args.cases} p50={median(timings):.2f}ms "
                  f"p95={quantiles(timings,n=100,method='inclusive')[94]:.2f}ms")
    finally:
        with app.app_context(), get_db().cursor() as cur:
            cur.execute("DELETE FROM issues WHERE issue_code LIKE 'BENCH-%%'")


if __name__ == "__main__":
    main()
