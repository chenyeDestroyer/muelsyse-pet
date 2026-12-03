"""Run the current Harbor benchmark from the package entry point."""
import sys


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["test"]:
        import argparse
        import os
        import unittest
        from .paths import PROJECT_ROOT, TESTS_ROOT

        argparse.ArgumentParser(description="运行项目回归测试").parse_args(args[1:])
        os.environ.setdefault("PET_MYSQL_DATABASE", "muelsyse")
        suite = unittest.defaultTestLoader.discover(str(TESTS_ROOT), top_level_dir=str(PROJECT_ROOT))
        return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1
    from .harbor_benchmark import main as harbor
    return harbor(args or ["--help"])


if __name__ == "__main__":
    raise SystemExit(main())
