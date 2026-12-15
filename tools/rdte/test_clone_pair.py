from pathlib import Path
import textwrap

source = Path(".github/workflows/disposable-mirror-clones.yml").read_text()
code = textwrap.dedent(source[source.index("          def check_pair"):source.index("          import sys,json,ssl,hashlib,socket")])
exec(code)
a = dict(assigned="a", serial="a", reported="", pool="1", cert="x")
b = dict(assigned="b", serial="b", reported="", pool="2", cert="y")
if check_pair(a,b) != dict(pair_verified=True,guest_uuid_verified=False,export_authorized=False):
    raise AssertionError("incomplete evidence")
if not check_pair(dict(a,reported="a"),dict(b,reported="b"))["guest_uuid_verified"]:
    raise AssertionError("complete evidence")
for change in [dict(serial="a"),dict(serial=None),dict(pool="1"),dict(cert="x"),dict(cert=""),dict(pool=""),dict(reported="a"),dict(assigned="a",serial="a")]:
    try:
        check_pair(a,dict(b,**change))
    except ValueError:
        continue
    raise AssertionError("unexpected pass")
print("2 evidence classifications and 8 refusals passed")
