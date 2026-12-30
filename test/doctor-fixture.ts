import { execFileSync } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { vaultTag } from '../src/snapshot-paths.ts'

export function publishPatrol(root: string, vault: string, scenario: 'clean' | 'issue' | 'partial' | 'interrupt') {
  execFileSync(process.env.UAM_TEST_PYTHON ?? 'python3', ['-B', '-c', `
import datetime, sys
from pathlib import Path
from unittest.mock import patch
from unified_memory.app.maintain import dispatch, health
vault, scenario = Path(sys.argv[1]), sys.argv[2]
report = dict(ok=True, issues=[], index=dict(memories=2, vectors=2), inbox=dict(count=0),
              conflicts=dict(count=0), orphanIndexes=dict(count=0), embeddings=dict(status='ready'),
              canonical=dict(duplicateLines=[], unindexedNotes=dict(count=1)))
if scenario == 'issue':
    report['issues'] = [dict(code='unindexed-notes', object='internal-note', message='internal detail')]
write = dispatch.atomic_write
def publish(path, text):
    if scenario == 'interrupt' and path == dispatch.projection_path(vault):
        raise OSError('interrupted')
    write(path, text)
with patch.object(health, 'doctor', return_value=report), patch.object(dispatch, 'atomic_write', side_effect=publish):
    result = dispatch.run(vault, datetime.datetime.now(), lambda routes, frozen: dict(
        jobsComplete=scenario != 'partial', runReason='catchup'))
assert result['published'] == (scenario != 'interrupt')
`, vault, scenario], { cwd: join(process.cwd(), 'core'), stdio: 'pipe', env: {
    ...process.env, UNIFIED_MEMORY_INDEX_DB: join(root, 'index.db'), UNIFIED_MEMORY_STATE_DIR: join(root, 'state'),
    UNIFIED_MEMORY_VAULT: vault, HOME: root,
  } })
  return readFileSync(join(root, `doctor-${vaultTag(vault)}.json`), 'utf8')
}
