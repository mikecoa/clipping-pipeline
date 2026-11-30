import warnings

# pyannote warns at import that torchcodec can't load FFmpeg; the pipeline never
# decodes audio through torchcodec (see compat.py), and the long traceback buried
# real errors in run logs.
warnings.filterwarnings("ignore", message=r"\s*torchcodec is not installed correctly")
