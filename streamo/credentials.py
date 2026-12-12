import json
from collections.abc import Mapping
from pathlib import Path

from reccy.runtime.files import atomic_output


def write_private_toml(path: Path, values: Mapping[str, str]) -> None:
    path = path.expanduser()
    contents = ''.join(f'{k} = {json.dumps(v)}\n' for k, v in values.items())
    with atomic_output(path) as temporary:
        temporary.chmod(0o600)
        temporary.write_text(contents)
