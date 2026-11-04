"""Keep unmodified tool-supplied JNI helpers current under the harness writer lock."""

import hashlib
import re
from pathlib import Path

from utils.records import digest, read_json, write_json, write_text_atomic


PROBE_SOURCE = Path(__file__).parent / 'workflows/unidbg/src/lightre/support/ProbeJni.java'
# The original shipped probe predates per-harness support manifests.
LEGACY_PROBE_SHA256 = frozenset({
    'cf6c3e183bd671f6382d5fdea1b1d26501ddc520b7a9a8fe291a2c6f75a18b0c',
})
PROBE_PATH = Path('src/main/java/lightre/support/ProbeJni.java')


def _local(harness, path):
    """Reject symlinks before reading or replacing any managed path."""
    path.relative_to(harness)
    for item in (path, *path.parents):
        if item == harness:
            break
        if item.is_symlink():
            raise ValueError(f'Harness support path cannot be a symlink: {item}')
    return path


def _probes(harness):
    root = _local(harness, harness / 'src')
    result = []
    for path in sorted(root.rglob('ProbeJni.java')):
        _local(harness, path)
        if re.search(r'\bpackage\s+lightre\.support\s*;', path.read_text(encoding='utf-8')):
            result.append(path)
    return result


def support_updates(harness):
    """Read-only check used before deciding to retain a finished task's result."""
    harness = Path(harness).resolve()
    manifest = _local(harness, harness / '.lightre-support.json')
    saved = read_json(manifest).get('files', {}) if manifest.exists() else {}
    current = digest(PROBE_SOURCE)
    return any((sha := digest(path)) != current and
               (sha in LEGACY_PROBE_SHA256 or saved.get(str(path.relative_to(harness))) == sha)
               for path in _probes(harness))


def sync_support(harness, *, install=False):
    """Install/update exact tool copies; customized helpers and historical Runs stay intact.

    The caller must hold the SO/harness writer locks. This function only touches
    the editable harness, never a saved Run. ``install`` is for generated projects;
    unrelated configured projects only update helpers they already contain.
    """
    harness = Path(harness).resolve()
    manifest = _local(harness, harness / '.lightre-support.json')
    saved = read_json(manifest).get('files', {}) if manifest.exists() else {}
    registered = dict(saved)
    body = PROBE_SOURCE.read_bytes().decode('utf-8')
    current = hashlib.sha256(body.encode('utf-8')).hexdigest()
    paths = _probes(harness)
    if not paths and install:
        paths = [_local(harness, harness / PROBE_PATH)]
    result = []
    for path in paths:
        relative = str(path.relative_to(harness))
        before = digest(path) if path.exists() else None
        if before == current:
            status = 'current'
        elif before is None or before in LEGACY_PROBE_SHA256 or saved.get(relative) == before:
            if before is not None:
                backup = _local(harness, harness / '.lightre-support-backups' / f'{before}.java')
                backup.parent.mkdir(parents=True, exist_ok=True)
                if not backup.exists():
                    write_text_atomic(backup, path.read_bytes().decode('utf-8'))
            path.parent.mkdir(parents=True, exist_ok=True)
            write_text_atomic(path, body)
            status = 'installed' if before is None else 'updated'
        else:
            # Do not register a customized copy as safe to overwrite next time.
            result.append({'path': relative, 'status': 'customized', 'sha256': before})
            continue
        registered[relative] = current
        result.append({'path': relative, 'status': status, 'sha256': current})
    if registered != saved or (result and not manifest.exists()):
        write_json(manifest, {'files': registered})
    return result
