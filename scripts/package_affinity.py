"""Create a self-contained Guacamole script from a trusted local build only."""

import base64
import hashlib
from pathlib import Path
import textwrap
import zlib

ROOT = Path(__file__).resolve().parents[1]


def package(script, helper):
    digest = hashlib.sha256(helper).hexdigest()
    if f'digest = "{digest}"' not in script:
        raise ValueError(f"Unrecognized helper SHA256 {digest}. Check build provenance and compiler version.")
    payload = base64.b64encode(zlib.compress(helper, 9)).decode("ascii")
    data = "\n".join(textwrap.wrap(payload, 100))
    placeholder = 'binary = Path("iio-affinity-armv7").read_bytes()'
    if script.count(placeholder) != 1:
        raise ValueError("Expected one ARM helper input")
    return script.replace(placeholder, "import base64, zlib\n    binary = zlib.decompress("
                          f'base64.b64decode("""\n{data}\n"""))')


if __name__ == "__main__":
    out = ROOT / "build/affinity"
    source = (ROOT / "scripts/pluto_iio_check.sh").read_text()
    bundle = package(source, (out / "iio-affinity-armv7").read_bytes())
    dest = out / "pluto-affinity.sh"
    dest.write_text(bundle)
    print(dest)
