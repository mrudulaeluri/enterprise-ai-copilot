"""Check Larkfield's data files and print how much they contain.

Run with: python -m larkfield.check [data directory]
"""

import sys
from collections import Counter
from pathlib import Path

from pydantic import ValidationError
from yaml import YAMLError

from copilot.permissions import load_permissions
from larkfield.company import load_company_data
from larkfield.validation import check_all


def main() -> int:
    permissions = load_permissions()
    try:
        data = load_company_data(Path(sys.argv[1]) if len(sys.argv) > 1 else None)
    except (ValidationError, YAMLError) as error:
        print(f"REJECTED: {error}")
        return 1

    problems = check_all(data, permissions)
    for problem in problems:
        print(f"REJECTED: {problem}")
    if problems:
        return 1

    counts = Counter(fact.label for fact in data.facts)
    for label in permissions.labels:
        print(f"{label:<28}{counts[label]:>4}")
    print(f"{'all facts':<28}{len(data.facts):>4}")
    print(f"{'with an earlier value':<28}{sum(f.earlier is not None for f in data.facts):>4}")
    print(f"{'unanswerable topics':<28}{len(data.unanswerable):>4}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
