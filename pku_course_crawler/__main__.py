"""支持 `python -m pku_course_crawler ...` 直接运行。"""
import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
