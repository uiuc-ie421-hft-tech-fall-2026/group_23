"""Create a self-contained Guacamole script from a trusted local build only."""

import base64
import hashlib
from pathlib import Path
import textwrap
import lzma

ROOT = Path(__file__).resolve().parents[1]


def package(script, helper):
    digest = hashlib.sha256(helper).hexdigest()
    if f'digest = "{digest}"' not in script:
        raise ValueError(f"Unrecognized helper SHA256 {digest}. Check build provenance and compiler version.")
    payload = base64.b85encode(lzma.compress(helper)).decode("ascii")
    # Keep paste size below 64 KiB even with CRLF clipboard conversion.
    data = "\n".join(textwrap.wrap(payload, 200))
    script = "".join(line for line in script.splitlines(keepends=True)
                     if not line.lstrip().startswith("# "))
    placeholder = 'binary = Path("iio-affinity-armv7").read_bytes()'
    if script.count(placeholder) != 1:
        raise ValueError("Expected one ARM helper input")
    return script.replace(placeholder, "import base64, lzma\n    binary = lzma.decompress("
                          f'base64.b85decode("""\n{data}\n""".replace("\\n","")))')


if __name__ == "__main__":
    out = ROOT / "build/affinity"
    source = (ROOT / "scripts/pluto_iio_check.sh").read_text()
    bundle = package(source, (out / "iio-affinity-armv7").read_bytes())
    if len(bundle.replace("\n", "\r\n").encode()) >= 65536:
        raise ValueError("Paste bundle exceeds 64 KiB")
    dest = out / "pluto-affinity.sh"
    dest.write_text(bundle)
    print(dest)
