import { execFile } from 'node:child_process'
import { delimiter } from 'node:path'
import { promisify } from 'node:util'
import { MAX_OUTPUT, TIMEOUT_MS } from './utils.ts'
import type { PluginConfig } from './types.ts'

const execute = promisify(execFile)

const READ_PREVIEW = `
from contextlib import closing
from pathlib import Path
import sys
from unified_memory.app.query import preview
from unified_memory.domain.markdown import redact
from unified_memory.infra.store.readonly import open_readonly
from unified_memory.infra.store.schema import index_db_for
from unified_memory.infra.vault import ensure_vault

vault, view, limit = Path(sys.argv[1]).resolve(), sys.argv[2], int(sys.argv[3])
ensure_vault(vault)
if view == 'forgetting':
    db = index_db_for(vault)
    wal, shm = Path(str(db) + '-wal'), Path(str(db) + '-shm')
    if any(path.is_symlink() for path in (db, wal, shm)) or (wal.exists() and not shm.is_file()):
        raise SystemExit(1)
    connection = open_readonly(vault)
    if connection is None:
        raise SystemExit(1)
    with closing(connection):
        rows = connection.execute(
            "SELECT id, doc, line, type, importance, access_count FROM memories "
            "WHERE status = 'active' ORDER BY access_count, importance LIMIT ?", (limit,))
        items = [dict(id=row['id'], doc=redact(Path(row['doc']).name), line=redact(row['line']),
                      type=row['type'], importance=row['importance'], accessCount=row['access_count'],
                      untrusted=True) for row in rows]
else:
    items = {'pending': preview._pending, 'recent': preview._recent}[view](vault, limit)
    for item in items:
        item['path'] = Path(item['path']).relative_to(vault).as_posix()
print(preview.envelope(view, dict(view=view, status='ok', count=len(items), items=items)))
`

export async function readPreviewSnapshot(cfg: PluginConfig, view: string, limit: number) {
  const { stdout } = await execute(cfg.pythonPath, ['-B', '-X', 'utf8', '-c', READ_PREVIEW, cfg.vaultPath, view, String(limit)], {
    env: { ...process.env, PYTHONPATH: [cfg.corePath, process.env.PYTHONPATH].filter(Boolean).join(delimiter) },
    timeout: TIMEOUT_MS, maxBuffer: MAX_OUTPUT, windowsHide: true,
  })
  return stdout
}
