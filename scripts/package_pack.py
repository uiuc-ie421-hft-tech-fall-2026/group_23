"""Bundle the reviewed ARM build with its hft02 runner."""
import base64
import hashlib
import lzma
from pathlib import Path
import textwrap

root = Path(__file__).resolve().parents[1]
out = root / "build/pack"
binary = (out / "pack-armv7").read_bytes()
script = (root / "scripts/pack_bench.sh").read_text()
digest = hashlib.sha256(binary).hexdigest()
if f'digest = "{digest}"' not in script:
    raise ValueError(f"Unrecognized build {digest}, verify compiler and source.")
data = "\n".join(textwrap.wrap(base64.b64encode(lzma.compress(binary)).decode(), 160))
script = script.replace('Path("pack-armv7").read_bytes()',
                        f'lzma.decompress(base64.b64decode("""\n{data}\n"""))')
if len(script.replace("\n", "\r\n").encode()) >= 65536:
    raise ValueError("Bundle too large")
(out / "pluto-pack.sh").write_text(script)
