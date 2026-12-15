import argparse
import json
import os
import sys
from getpass import getpass
from pathlib import Path

from .cases import BENCHMARK_CASES, ENGINEERING_CASES, MODES
from .evaluation import check_release, evaluate
from .roles import DeepSeekRoles
from .scoring import score_discount
from .storage import MySQLStore, StorageError
from .workflow import CASES, run


PROJECT_ROOT = Path(__file__).resolve().parent.parent
MYSQL_CONFIG = PROJECT_ROOT / ".env.mysql"
DEEPSEEK_CONFIG = PROJECT_ROOT / ".env.deepseek"


def deepseek_key() -> str:
    key = os.environ.pop("DEEPSEEK_API_KEY", "").strip()
    if not key and DEEPSEEK_CONFIG.is_file():
        try:
            for line in DEEPSEEK_CONFIG.read_text(encoding="utf-8-sig").splitlines():
                name, separator, value = line.partition("=")
                if separator and name.strip() == "DEEPSEEK_API_KEY":
                    key = value.strip()
                    if len(key) >= 2 and key[0] in ('"', "'") and key[-1] == key[0]:
                        key = key[1:-1].strip()
                    break
        except (OSError, UnicodeError) as error:
            raise ValueError("Could not read .env.deepseek. Save it as UTF-8 and check file access.") from error
    if not key and sys.stdin.isatty():
        key = getpass("DeepSeek API Key (input hidden): ").strip()
    if not key:
        raise ValueError("Set DEEPSEEK_API_KEY in .env.deepseek, the environment, or the terminal prompt.")
    return key


def open_mysql(enabled: bool) -> MySQLStore | None:
    if not enabled:
        return None
    store = MySQLStore(MYSQL_CONFIG)
    store.initialize()
    return store


def main() -> int:
    parser = argparse.ArgumentParser(description="CIFix workflow demonstration")
    commands = parser.add_subparsers(dest="command", required=True)
    execute = commands.add_parser("run")
    execute.add_argument("--case", choices=CASES, required=True)
    execute.add_argument("--output", type=Path, required=True)
    backends = execute.add_mutually_exclusive_group()
    backends.add_argument("--ollama-model", help="Use a local model to select approved fixture actions")
    backends.add_argument("--deepseek", nargs="?", const="deepseek-flash", metavar="MODEL",
                          help="Use DeepSeek to select approved fixture actions (default: deepseek-flash)")
    execute.add_argument("--docker-image", help="Run pytest in this local image")
    execute.add_argument("--generate", action="store_true", help="Generate repairs and design acceptance tests")
    execute.add_argument("--mode", choices=MODES, default="three")
    execute.add_argument("--mysql", action="store_true", help="Persist the run in the local CIFix database")
    inspect = commands.add_parser("inspect")
    source = inspect.add_mutually_exclusive_group(required=True)
    source.add_argument("--output", type=Path)
    source.add_argument("--run-id", help="Read the result, tasks and events from MySQL")
    score = commands.add_parser("score", help="Score an accepted discount repair using independent tests")
    score.add_argument("--output", type=Path, required=True, help="Existing run directory")
    score.add_argument("--docker-image", required=True, help="Run the holdout tests in this local image")
    evaluation = commands.add_parser("eval", help="Compare generated repairs across the holdout cases")
    evaluation.add_argument("--output", type=Path, required=True)
    evaluation.add_argument("--docker-image", required=True)
    evaluation.add_argument("--model", default="deepseek-flash")
    evaluation.add_argument("--cases", nargs="+", choices=BENCHMARK_CASES, default=list(BENCHMARK_CASES))
    evaluation.add_argument("--modes", nargs="+", choices=MODES, default=["single", "two", "three"])
    evaluation.add_argument("--mysql", action="store_true", help="Persist all evaluated runs in CIFix MySQL")
    acceptance_check = commands.add_parser("accept", help="Check the release criteria against a full evaluation")
    acceptance_check.add_argument("--summary", type=Path, required=True)
    acceptance_check.add_argument("--mode", choices=("three", "dynamic", "full"), default="dynamic")
    args = parser.parse_args()
    try:
        if args.command == "run":
            cloud = None
            if args.case in ENGINEERING_CASES and (args.deepseek or args.ollama_model or args.generate or args.mode != "three"):
                parser.error("Engineering cases use the scripted three-role workflow.")
            if args.generate and (not args.deepseek or not args.docker_image):
                parser.error("--generate requires --deepseek and --docker-image")
            if args.deepseek:
                cloud = DeepSeekRoles(args.deepseek, deepseek_key())
            result = run(args.case, args.output.resolve(), args.ollama_model,
                         docker_image=args.docker_image, deepseek=cloud, store=open_mysql(args.mysql), generate=args.generate,
                         mode=args.mode)
        elif args.command == "eval":
            result = evaluate(args.output.resolve(), cases=args.cases, modes=args.modes, model=args.model,
                              key=deepseek_key(), image=args.docker_image, store=open_mysql(args.mysql))
        elif args.command == "accept":
            result = check_release(json.loads(args.summary.read_text(encoding="utf-8")), args.mode)
        elif args.command == "score":
            result = score_discount(args.output.resolve(), args.docker_image)
        elif args.run_id:
            result = MySQLStore(MYSQL_CONFIG).inspect(args.run_id)
        else:
            result = json.loads((args.output / "result.json").read_text(encoding="utf-8"))
            print((args.output / "events.jsonl").read_text(encoding="utf-8"), end="")
    except FileExistsError:
        parser.error("output directory already exists; choose a new output directory")
    except FileNotFoundError as error:
        parser.error(str(error))
    except (StorageError, ValueError) as error:
        parser.exit(2, f"{error}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.command == "inspect":
        return 0
    return 0 if result["status"] in {
        "patch_verified", "retry_recovered", "holdout_passed", "evaluation_finished", "acceptance_passed",
    } else 1


if __name__ == "__main__":
    raise SystemExit(main())
