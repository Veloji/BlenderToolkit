"""Reference tools for Veloji's map pack format v1, route part.

The specification is the format v1 record (DOORS.md, ROUTE_PROFILE.md, FIXTURES.md and the three schemas). This package
is its first implementation: the canonical JSON rules, the pin grammar, the route profile blob vrp@1, the compiler from a
map source to a pack, the reader that validates a pack the way the game's C++ reader must, and the generator of the
fixture corpus that the C++ reader is tested against.

Run time: Python 3.11 or newer, standard library only, under "python -I". The package never evaluates input, never
starts a process and never opens a network connection; every read is bounded and every write stays inside the output
folder it was given (safefs.py).
"""

__version__ = "1.0.0"

# The name the compiler writes into manifest.provenance.compiler (the specification calls the tool mapc).
COMPILER_NAME = "veloji-mapc"
