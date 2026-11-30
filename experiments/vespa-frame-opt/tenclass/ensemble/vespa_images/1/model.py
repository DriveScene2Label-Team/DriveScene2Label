import os
import sys

sys.path[:0]=os.environ["VESPA_MODEL_PYTHON_PATH"].split(os.pathsep)
from prep_backends import ImagesModel as TritonPythonModel
