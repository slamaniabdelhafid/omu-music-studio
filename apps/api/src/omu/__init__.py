"""OMU backend package.

Memory (D-061): numpy and scipy each bundle OpenBLAS, which commits working memory for every
CPU thread when it is first imported (measured on the owner's 8-thread PC: +234 MB for numpy
and +272 MB for scipy.signal per process). OMU's audio work barely uses BLAS, so it runs with
one OpenBLAS thread unless the environment says otherwise. This must happen before numpy is
imported, which is why it lives here: every entry point (API, worker, scripts, tests) imports
the `omu` package first.
"""

import os

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
