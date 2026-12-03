"""Host-owned, project-scoped MCP settings. No executable settings are loaded from imported project files."""
from contextlib import closing
import json
from companion_harness import store_backend as storage
from uuid import uuid4

ROLES = ('supervisor', 'research', 'practice', 'learning', 'single')


class McpStore:
    def __init__(self, workspace):
        self.path = workspace.user_root / 'mcp-settings.sqlite'
        self.project = workspace.project_id

    def all(self):
        if not storage.exists(self.path, 'servers'):
            return {}
        with closing(storage.connect(self.path)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='servers'").fetchone():
                return {}
            rows = db.execute('SELECT name,record FROM servers WHERE project=?', (self.project,))
            return {name:json.loads(record) for name, record in rows}

    def change(self, entries, versions):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(storage.connect(self.path)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('CREATE TABLE IF NOT EXISTS servers(project TEXT,name TEXT,record TEXT,PRIMARY KEY(project,name))')
            for name, item in entries.items():
                row = db.execute('SELECT record FROM servers WHERE project=? AND name=?',(self.project,name)).fetchone()
                current = json.loads(row[0]) if row else {}
                if current.get('version') != versions.get(name):
                    raise ValueError('服务配置已变更，请重新打开设置')
                if item is not None and current and all(current.get(k) == item.get(k) for k in ('endpoint','tools','grants')):
                    continue
                if item is None:
                    db.execute('DELETE FROM servers WHERE project=? AND name=?',(self.project,name))
                else:
                    record = {**item, 'version':uuid4().hex}
                    db.execute('INSERT OR REPLACE INTO servers VALUES(?,?,?)',
                               (self.project,name,json.dumps(record,ensure_ascii=False)))

    @staticmethod
    def public(records):
        return {name:{'version':r.get('version'), 'transport':'http' if r['endpoint'].get('url') else 'stdio',
                      'tools':[{'name':t['name'], 'description':t['description']} for t in r['tools']],
                      'grants':r.get('grants',{})} for name,r in records.items()}
