#!/usr/bin/env bash
set -euo pipefail

# Show outdated Python packages
echo "Checking for outdated packages..."
OUTDATED=$(python3 -m pip list --outdated --format=freeze | cut -d= -f1 | tr '\n' ' ')

if [ -z "$OUTDATED" ]; then
  echo "All dependencies are up to date."
  exit 0
fi

echo "Upgrading: $OUTDATED"
python3 -m pip install -U $OUTDATED

# Freeze exact versions back to requirements.txt, leaving out the packages
# pinned in requirements-test.txt. requirements.txt is what production and
# self-hosted installs run, so test-only tools must not land there.
python3 -m pip freeze | python3 -c '
import re, sys
def norm(name):
    return re.sub(r"[-_.]+", "-", name).lower()
test_only = set()
for line in open("requirements-test.txt"):
    line = line.split("#")[0].strip()
    if line and not line.startswith("-"):
        test_only.add(norm(re.split(r"[\s;=<>!~\[]", line)[0]))
for line in sys.stdin:
    if norm(re.split(r"[\s;=<>!~\[@]", line.strip())[0]) not in test_only:
        sys.stdout.write(line)
' > requirements.txt

echo "Running tests after upgrade..."
python3 -m pytest

