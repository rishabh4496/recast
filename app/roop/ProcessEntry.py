class ProcessEntry:
    def __init__(self, filename: str, start: int, end: int, fps: float, paints=()):
        self.filename = filename
        self.finalname = None
        self.startframe = start
        self.endframe = end
        self.fps = fps
        self.paints = paints     # painted masks, see roop/paint.py
