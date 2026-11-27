# Double-click this file to start BLACKEYE without a terminal window.
# If something goes wrong, the error is saved to blackeye_error.txt in this folder.
import os, sys, traceback
HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE); sys.path.insert(0, HERE)
if sys.stdout is None:
    sys.stdout = sys.stderr = open(os.devnull, "w")
try:
    import blackeye
    blackeye.main()
except Exception:
    with open(os.path.join(HERE, "blackeye_error.txt"), "w") as f:
        f.write(traceback.format_exc())
os._exit(0)
