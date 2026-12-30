#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${REPO_ROOT}"

WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/unixnu-qvanise-host-tests.XXXXXX")"
trap 'rm -rf "${WORK_DIR}"' EXIT

CC="${CC:-gcc}"
CFLAGS=(-std=c11 -Wall -Wextra -Werror -O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer)

echo "==> [1/5] Checking zero personal paths in scripts/, tools/, userspace/, os/ipados-18.6.2-22G100/scripts/..."
if grep -RInE '/Volumes/data/|/home/developer/|jlw@m3-max\.local' \
     scripts/ tools/ userspace/ os/ipados-18.6.2-22G100/scripts/; then
  echo "ERROR: Personal machine path detected!" >&2
  exit 1
fi

echo "==> [2/5] Syntax-checking shell scripts (bash -n)..."
while IFS= read -r -d '' sh_file; do
  bash -n "${sh_file}"
done < <(find scripts tools userspace os/ipados-18.6.2-22G100/scripts tests -maxdepth 3 -name '*.sh' -print0)

echo "==> [3/5] Syntax-checking Python scripts (py_compile to scratch dir)..."
PYTHONDONTWRITEBYTECODE=1 python3 - "${WORK_DIR}" <<'PYEOF'
import py_compile, sys
from pathlib import Path

work = Path(sys.argv[1])
targets = []
for root in ("scripts", "userspace", "os/ipados-18.6.2-22G100/scripts", "tests"):
    p = Path(root)
    if p.exists():
        targets.extend(sorted(p.rglob("*.py")))
for idx, py in enumerate(targets):
    py_compile.compile(str(py), cfile=str(work / f"chk_{idx}.pyc"), doraise=True)
print(f"Compiled {len(targets)} Python file(s) cleanly.")
PYEOF

echo "==> [4/5] Building & running C11 ASan/UBSan Soft-ISP test suite..."
"${CC}" "${CFLAGS[@]}" \
  -Itests/stubs \
  -Iuserspace/camera \
  tests/test_nt01_soft_isp.c \
  userspace/camera/nt01_soft_isp.c \
  -lm \
  -o "${WORK_DIR}/test_nt01_soft_isp"
"${WORK_DIR}/test_nt01_soft_isp"

echo "==> [5/5] Running Python stdlib unittest suite..."
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p "test_*.py" -v

echo "==> ALL UniXNU-qvanise host tests PASSED!"
