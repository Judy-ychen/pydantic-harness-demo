"""Run the standalone local Git checks. The adapter lives in integrations/git_sync.py."""

import argparse
import json

if __name__ == "__main__":
    from tests.check_git_sync import self_check

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-check", action="store_true", required=True)
    parser.parse_args()
    print(json.dumps(self_check(), ensure_ascii=False, indent=2))
