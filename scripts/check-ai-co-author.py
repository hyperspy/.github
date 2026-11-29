"""Run the shared commit-message hook without installing the package."""

from hyperspy_ai_co_author import check_commit_message, main

__all__ = ["check_commit_message", "main"]

if __name__ == "__main__":
    raise SystemExit(main())
