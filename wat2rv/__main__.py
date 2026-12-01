"""Lets you run the compiler with: python3 -m wat2rv FILE.wat"""
import sys

from .main import main

sys.exit(main())
