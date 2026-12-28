from roop.identity import combine

class FaceSet:
    faces = []
    ref_images = []
    embeddings_backup = None

    def __init__(self):
        self.faces = []
        self.ref_images = []
        self.embeddings_backup = None
        self.face_3d = None   # populated by face_3d_recon when use_3d_recon is enabled
        # Multi-angle source bank: list of (yaw_deg, pitch_deg) or None per face in self.faces
        # Populated by ProcessMgr.initialize() when use_source_bank is enabled.
        self.face_poses = None  # type: list[tuple[float, float] | None] | None

    def AverageEmbeddings(self, clear=None):
        """The first face stands for all of them. `clear` says how clear each picture is, 0 to 1."""
        if len(self.faces) > 1 and self.embeddings_backup is None:
            self.embeddings_backup = self.faces[0]['embedding']
            self.faces[0]['embedding'], _ = combine([face.embedding for face in self.faces], clear)
