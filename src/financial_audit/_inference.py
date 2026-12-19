"""Private subprocess entry point. Only a ratio, rule and eligible quote enter inference."""

import json
import sys

from .model import infer

if __name__ == "__main__":
    print(json.dumps(infer(json.load(sys.stdin), sys.argv[1])))
