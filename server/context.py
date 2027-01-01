"""What the feature modules (quality, problems, night, remote, files) share with the app."""
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable


@dataclass
class Context:
    app: Any
    engine: Any
    data: Path              # the data folder
    saved: Any              # settings.Store
    facesets: Any
    sources: dict           # id -> Source
    targets: dict           # id -> media.Target
    publish: Callable       # sends an event to every open page, phones too: never put a secret in one
    find: Callable          # find(table, key, "file") or a 404
    add_target: Callable    # add_target(path, name) -> Target.info(); the file itself stays where it is
    add_sources: Callable   # add_sources(path, name) -> [Source.info()], the same for a picture or .fsz file
    result_path: Callable   # result_path(name) -> Path or a 404
    open_result: Callable   # open_result(name) -> media.Target of a result, kept for the next call
    restore_cast: Callable = lambda: None   # puts the saved faces back into the cast
    on_start: list = field(default_factory=list)    # called when the server starts, may be async
    on_stop: list = field(default_factory=list)     # called when it stops, may be async
    hello: dict = field(default_factory=dict)       # name -> function; its answer goes to a page that connects

    @property
    def jobs(self):
        """The job queue. It exists once the server has started."""
        return self.app.state.jobs
