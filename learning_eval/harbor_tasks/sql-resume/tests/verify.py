"""Read the final databases independently from the agent."""
import os
import hashlib
import re
import pymysql
from contextlib import closing
from pathlib import Path


def query(path, sql):
    suffix = hashlib.sha256(str(path.resolve()).encode()).hexdigest()[:24]
    names = ('resume_jobs','resume_attempts','practice_archives','lab_workflow_receipts')
    sql = re.sub(r'\b('+'|'.join(names)+r')\b', lambda m: '`'+m[0]+'__'+suffix+'`', sql)
    with closing(pymysql.connect(host='db', user='muelsyse', database='muelsyse',
                                 password=os.environ['PET_MYSQL_TEST_PASSWORD'])) as db, db.cursor() as cur:
        cur.execute(sql)
        return list(cur.fetchall())


def verify(root):
    jobs = root / "jobs.sqlite"
    assert query(jobs, "SELECT user_id, project_id, thread_id, status FROM resume_jobs") == [
        ("u", "p", "t", "completed")]
    assert query(jobs, """SELECT a.command_id, a.status FROM resume_attempts a JOIN resume_jobs j
                       ON j.job_id=a.job_id ORDER BY a.started""") == [
        ("kill-sql", "interrupted"), ("resume", "completed")]
    stores = [Path(p) for (p,) in query(jobs, "SELECT location FROM repository_stores") if Path(p).is_relative_to(root/'work') and Path(p).name=='learning.sqlite']
    assert len(stores) == 1, stores
    db = stores[0]
    assert query(db, "SELECT user_id, question FROM practice_archives") == [("u", "1+1等于几？")]
    assert query(db, "SELECT COUNT(*) FROM lab_workflow_receipts") == [(1,)]
    assert query(db, """SELECT count(*) FROM practice_archives a JOIN lab_workflow_receipts r
                     ON r.user_id=a.user_id AND r.operation_id=a.source_key
                     WHERE JSON_UNQUOTE(json_extract(r.result,'$.archive_id')) COLLATE utf8mb4_0900_bin=a.archive_id
                       AND json_extract(r.result,'$.saved')=CAST('true' AS JSON)""") == [(1,)]
    assert query(db, "CHECK TABLE practice_archives QUICK")[0][-1] == "OK" 
    print("Verified one resumed job, two attempts, one exercise and one receipt.")


if __name__ == "__main__":
    verify(Path("/trial"))
