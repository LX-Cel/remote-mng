"""Read-only discovery of operations already known to this manager."""
import json
from pathlib import PurePosixPath

from .errors import RemoteError


# Keep the original record kind and ID so a discovery result can be passed to
# the existing type-specific status, logs or recovery command.
RECORD_KINDS = {
    "command": ("exec", "session_exec", "session_step", "workflow_local"),
    "job": ("job_reference",),
    "session": ("session",),
    "transfer": ("transfer", "console_file_request"),
    "test": ("test_run",),
    "workflow": ("workflow_run",),
}
FILTERS = ("target", "target_generation", "source", "state", "kind", "query")
ACTIVE_STATES = "('open','running','pending','queued')"

# More than one local submission can refer to a single Helper job. A later
# observation (including a terminal one) supersedes earlier observations. When
# one status read updated several references together, prefer the oldest request.
_LATEST_JOB_REFERENCE = """(SELECT j.id FROM records j WHERE j.kind='job_reference'
      AND json_extract(j.data,'$.target_generation') IS candidate.target_generation
      AND json_extract(j.data,'$.target')=candidate.target AND json_extract(j.data,'$.job_id')=candidate.job_id
      AND json_extract(j.data,'$.observed_at') IS NOT NULL
      ORDER BY json_extract(j.data,'$.observed_at') DESC,json_extract(j.data,'$.created_at'),j.id LIMIT 1)"""


def index_workflow_activity(db):
    """Index explicit resources only, including earlier attempts. Never inspect free-form output for IDs."""
    with db:
        fresh = not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='workflow_activity'").fetchone()
        db.execute("""CREATE TABLE IF NOT EXISTS workflow_activity (
            run_id TEXT NOT NULL, operation_id TEXT NOT NULL, PRIMARY KEY (run_id,operation_id)) WITHOUT ROWID""")
        db.execute("CREATE INDEX IF NOT EXISTS workflow_activity_by_operation ON workflow_activity(operation_id)")
        # The index is also maintained when an older binary writes the journal after a rollback.
        def insert(source, row):
            return f"""INSERT OR IGNORE INTO workflow_activity (run_id,operation_id)
                SELECT run_id,resource.value FROM (
                    SELECT {row}.id AS run_id, step.value AS entry
                      FROM {source}json_each({row}.record, '$.steps') step
                    UNION ALL
                    SELECT {row}.id, attempt.value FROM {source}json_each({row}.record, '$.steps') step,
                        json_each(step.value, '$.attempts') attempt
                ) entries, json_each(entries.entry, '$.resource') resource
                WHERE resource.key IN ('operation_id','download_operation_id','snapshot_download_operation_id',
                                       'upload_operation_id','test_run_id')
                AND resource.type='text' AND length(resource.value)>0"""
        if fresh:
            db.execute(insert("workflow_runs r, ", "r"))
        for event, clause in (("insert", "INSERT"), ("update", "UPDATE OF record")):
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS workflow_activity_{event}
                AFTER {clause} ON workflow_runs BEGIN {insert("", "NEW")}; END""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS workflow_activity_delete AFTER DELETE ON workflow_runs
            BEGIN DELETE FROM workflow_activity WHERE run_id=OLD.id; END""")


def linked_runs(db, ids):
    if not ids:
        return {}
    return dict(db.execute("""SELECT operation_id,run_id FROM workflow_activity
                           WHERE operation_id IN (SELECT value FROM json_each(?))""", (json.dumps(ids),)))


def _catalog(kind):
    branches = []
    for category, records in RECORD_KINDS.items():
        if kind and category != kind:
            continue
        if category == "test":
            branches.append("SELECT id,'test','test_run',data,NULL FROM testing_runs")
        elif category == "workflow":
            # Bindings also contain local project paths. Only roles with a saved
            # device identity belong in a device search or its public result.
            branches.append("""SELECT id,'workflow','workflow_run',record,
                (SELECT json_group_array(json_object('target',b.value,'target_generation',
                        json_extract(d.value,'$.target_generation')))
                 FROM json_each(record,'$.target_bindings') d
                 JOIN json_each(record,'$.bindings') b ON b.key=d.key) FROM workflow_runs""")
        else:
            kinds = ",".join("'" + name + "'" for name in records)
            condition = ""
            devices = "NULL"
            if category == "transfer":
                condition = "AND (kind!='console_file_request' OR json_extract(data,'$.operation_id') IS NULL)"
                devices = """CASE WHEN json_extract(data,'$.direction')='relay' THEN json_array(
                    json_object('target',json_extract(data,'$.source_target'),
                                'target_generation',json_extract(data,'$.source_target_generation')),
                    json_object('target',json_extract(data,'$.target'),
                                'target_generation',json_extract(data,'$.target_generation'))) END"""
            branches.append(f"SELECT id,'{category}',kind,data,{devices} FROM records WHERE kind IN ({kinds}) {condition}")
    return " UNION ALL ".join(branches)


def _fields(item):
    path = item.pop("remote_path")
    item.pop("source_remote_path")
    if isinstance(path, str) and path:
        item["label"] = PurePosixPath(path).name or None
    source_kind = item.pop("source_kind")
    item["source"] = {
        "kind": source_kind,
        "id": item.pop("source_id"),
        "name": item.pop("source_name"),
    }
    encoded = item.pop("devices")
    if encoded:
        item["targets"] = json.loads(encoded)
    return item


def activity_page(manager, *, target="", target_generation="", source="", state="", kind="", query="", offset=0, limit=25,
                  since=None, until=None, grouped=False):
    if type(grouped) is not bool:
        raise RemoteError("invalid_params", "grouped must be a boolean")
    for value in (target, target_generation, source, state, kind, query):
        if not isinstance(value, str) or len(value) > 256:
            raise RemoteError("invalid_params", "Activity filters must be strings up to 256 characters")
    if (kind and kind not in RECORD_KINDS) or type(offset) is not int or not 0 <= offset <= 2**53 - 1 or (
            type(limit) is not int or not 1 <= limit <= 100):
        raise RemoteError("invalid_params", "Use a known activity kind, a nonnegative offset and a limit of 1 to 100")
    args = {"target": target, "generation": target_generation, "source": source, "state": state,
            "query": query.strip(), "offset": offset, "limit": limit, "live": json.dumps(list(manager.sessions))}
    filters = []
    if any(value is not None and (type(value) is not int or not 0 <= value < 2**53) for value in (since, until)):
        raise RemoteError("invalid_params", "Activity time bounds must be nonnegative Unix seconds")
    if since is not None and until is not None and since >= until:
        raise RemoteError("invalid_params", "The start of the interval must precede its end")
    if since is not None:
        filters.append("updated_at >= :since")
        args["since"] = since
    if until is not None:
        filters.append("updated_at < :until")
        args["until"] = until
    if target or target_generation:
        filters.append("""((devices IS NULL AND (:target='' OR target=:target)
            AND (:generation='' OR target_generation=:generation)) OR
            (devices IS NOT NULL AND EXISTS (SELECT 1 FROM json_each(devices) d WHERE
            (:target='' OR json_extract(d.value,'$.target')=:target)
            AND (:generation='' OR json_extract(d.value,'$.target_generation')=:generation))))""")
    if source:
        filters.append(":source IN (source_kind,source_id,source_name)")
    if state:
        filters.append(":state IN (state,status_group)")
    if args["query"]:
        search = ("id", "request_id", "job_id", "session_id", "target", "target_generation", "workflow_id",
                  "workflow_run_id", "label", "remote_path", "source_remote_path", "source_id", "source_name", "source_kind")
        terms = [f"instr(lower({field}),lower(:query))>0" for field in search]
        terms.append("""EXISTS (SELECT 1 FROM json_each(devices) d
            WHERE instr(lower(json_extract(d.value,'$.target')),lower(:query))>0)""")
        if generations := manager.lifecycle.names.matching_generations(args["query"]):
            args["display_matches"] = json.dumps(generations)
            terms.extend(("target_generation IN (SELECT value FROM json_each(:display_matches))",
                          """EXISTS (SELECT 1 FROM json_each(devices) d WHERE
                             json_extract(d.value,'$.target_generation') IN (SELECT value FROM json_each(:display_matches)))"""))
        filters.append("(" + " OR ".join(terms) + ")")
    where = " AND ".join(filters) or "1"
    # A filter matching only the child must still reveal the original receipt.
    collapse = """WHERE kind='workflow' OR id NOT IN (
        SELECT operation_id FROM workflow_activity WHERE run_id IN
            (SELECT id FROM filtered WHERE kind='workflow'))""" if grouped and not kind else ""
    # Use the full matching set for both count and page in one SQLite statement.
    # The left join keeps the count available on an empty/out-of-range page.
    sql = f"""WITH catalog(id,kind,record_kind,data,devices) AS ({_catalog(kind)}),
      projected AS (
        SELECT id,kind,record_kind,devices,
          json_extract(data,'$.target') AS target, json_extract(data,'$.target_generation') AS target_generation,
          coalesce(json_extract(data,'$.state'),'unknown') AS recorded_state,
          coalesce(json_extract(data,'$.created_by.kind'), CASE WHEN json_extract(data,'$.source')='developer_console'
            THEN 'console' ELSE 'unknown' END) AS source_kind,
          json_extract(data,'$.created_by.id') AS source_id, json_extract(data,'$.created_by.name') AS source_name,
          json_extract(data,'$.created_at') AS created_at,
          coalesce(json_extract(data,'$.updated_at'),json_extract(data,'$.created_at')) AS updated_at,
          coalesce(json_extract(data,'$.request_id'), CASE WHEN record_kind='transfer' THEN (
            SELECT json_extract(f.data,'$.request_id') FROM records f WHERE f.kind='console_file_request'
                AND json_extract(f.data,'$.operation_id')=catalog.id LIMIT 1) END) AS request_id,
          json_extract(data,'$.job_id') AS job_id, json_extract(data,'$.session_id') AS session_id,
          json_extract(data,'$.observed_at') AS observed_at, json_extract(data,'$.workflow_id') AS workflow_id,
          json_extract(data,'$.run_id') AS workflow_run_id,
          CASE kind WHEN 'test' THEN json_extract(data,'$.test') WHEN 'workflow' THEN json_extract(data,'$.name') END AS label,
          CASE kind WHEN 'transfer' THEN json_extract(data,'$.remote_path') END AS remote_path,
          CASE kind WHEN 'transfer' THEN json_extract(data,'$.source_remote_path') END AS source_remote_path,
          json_extract(data,'$.direction') AS direction, json_extract(data,'$.verdict') AS verdict
        FROM catalog
      ), latest AS (
        SELECT *, CASE WHEN kind='job' AND recorded_state IN {ACTIVE_STATES} AND observed_at IS NOT NULL
           AND job_id IS NOT NULL AND id!={_LATEST_JOB_REFERENCE} THEN 'superseded'
           ELSE recorded_state END AS state
        FROM projected candidate
      ), classified AS (
        SELECT *, CASE
          WHEN kind='session' AND state IN ('open','closing','close_failed','pending') THEN
            CASE WHEN state='open' AND id IN (SELECT value FROM json_each(:live)) THEN 'active' ELSE 'attention' END
          WHEN kind='job' AND state IN {ACTIVE_STATES} AND (observed_at IS NULL OR job_id IS NULL) THEN 'attention'
          WHEN state IN {ACTIVE_STATES} THEN 'active'
          WHEN state IN ('succeeded','completed','closed','disconnected','cancelled','skipped','stopped','superseded')
               AND coalesce(verdict,'') NOT IN ('unknown','fail') THEN 'finished'
          ELSE 'attention' END AS status_group
        FROM latest
      ), filtered AS (SELECT * FROM classified WHERE {where}),
      matching AS (SELECT * FROM filtered {collapse}),
      page AS (SELECT * FROM matching ORDER BY updated_at DESC,kind,id LIMIT :limit OFFSET :offset)
      SELECT total,page.* FROM (SELECT count(*) AS total FROM matching)
        LEFT JOIN page ON 1 ORDER BY updated_at DESC,kind,id"""
    cursor = manager.store.db.execute(sql, args)
    fields = [entry[0] for entry in cursor.description][1:]
    rows = cursor.fetchall()
    items = []
    labels = manager.lifecycle.names.labels()
    for row in rows:
        if row[1] is None:
            continue
        item = _fields(dict(zip(fields, row[1:])))
        for device in item.get("targets") or [item]:
            if title := labels.get(device.get("target_generation")):
                device["target_display_name"] = title
        if devices := item.get("targets"):
            device = next(d for d in devices if (not target or d["target"] == target)
                          and (not target_generation or d["target_generation"] == target_generation))
            item.update(device)
        items.append(item)
    parents = linked_runs(manager.store.db, [item["id"] for item in items if item["kind"] != "workflow"])
    for item in items:
        if item["id"] in parents:
            item["workflow_run_id"] = parents[item["id"]]
    workflows = [item for item in items if item["kind"] == "workflow"]
    if workflows:
        summaries = manager.workflows.runner.activity_summaries([item["id"] for item in workflows])
        counts = dict(manager.store.db.execute("""SELECT run_id,count(*) FROM workflow_activity
                      WHERE run_id IN (SELECT value FROM json_each(?)) GROUP BY run_id""",
                      (json.dumps([item["id"] for item in workflows]),)))
        for item in workflows:
            item.update(summaries.get(item["id"], {}))
            if item["id"] in counts:
                item["operation_count"] = counts[item["id"]]
    total = rows[0][0]
    return {"items": items, "total": total, "offset": offset, "limit": limit,
            "next_offset": offset + limit if offset + limit < total else None}


def device_counts(manager, bindings):
    """Group by the reviewed identity. The overview never contacts the devices."""
    result = {(name, gen): {"commands": 0, "sessions": 0, "jobs": 0, "jobs_observed_at": None}
              for name, gen, _ in bindings}
    if not result:
        return result
    sql = f"""WITH current(name,gen) AS (
        SELECT json_extract(value,'$[0]'),json_extract(value,'$[1]') FROM json_each(:bindings)),
      resources AS (
        SELECT name AS target,gen AS target_generation,kind,id,json_extract(data,'$.state') AS state,
          json_extract(data,'$.job_id') AS job_id,json_extract(data,'$.observed_at') AS observed
        FROM records JOIN current ON json_extract(data,'$.target')=name AND json_extract(data,'$.target_generation')=gen
        WHERE kind IN ('exec','session_exec','session_step','job_reference','session') AND json_extract(data,'$.state') IN {ACTIVE_STATES})
      SELECT target,target_generation,count(CASE WHEN kind IN ('exec','session_exec','session_step') THEN 1 END),
        count(CASE WHEN kind='session' AND state='open' AND id IN (SELECT value FROM json_each(:live)) THEN 1 END),
        count(DISTINCT CASE WHEN kind='job_reference' AND observed IS NOT NULL THEN job_id END),
        min(CASE WHEN kind='job_reference' AND job_id IS NOT NULL THEN observed END)
      FROM resources candidate WHERE kind!='job_reference' OR (observed IS NOT NULL AND id={_LATEST_JOB_REFERENCE})
      GROUP BY target,target_generation"""
    for name, gen, commands, sessions, jobs, observed_at in manager.store.db.execute(
            sql, {"bindings": json.dumps(list(result)), "live": json.dumps(list(manager.sessions))}):
        result[name, gen].update(commands=commands, sessions=sessions, jobs=jobs, jobs_observed_at=observed_at)
    return result
