module.exports = {
  run: [{
    when: "{{exists('app/env/.recast-setup-state.json')}}",
    method: "shell.run",
    params: {
      // Keep the last good revision for setup, and hide Start before touching source.
      // The conditional also resumes safely after an earlier interrupted update.
      message: "python -c \"from pathlib import Path; p=Path('app/env/.recast-setup-state.json'); q=p.with_name('.recast-setup-state.previous.json'); p.is_file() and (q.unlink(missing_ok=True), p.replace(q))\""
    }
  }, {
    method: "shell.run",
    params: {
      // Restore readiness on pull failure; a successfully pulled tree stays invalidated for setup.
      message: "git pull --ff-only || (if exist app\\env\\.recast-setup-state.previous.json move /Y app\\env\\.recast-setup-state.previous.json app\\env\\.recast-setup-state.json >nul & echo Error^: the newest version could not be fetched, see the lines above & exit /b 1)"
    }
  }, {
    when: "{{exists('app/env') && !exists('app/env/.recast-python312.json')}}",
    method: "shell.run",
    params: {
      message: "python -m server.setup --preflight"
    }
  }, {
    when: "{{exists('app/env') && !exists('app/env/.recast-python312.json')}}",
    method: "fs.rm",
    params: {
      path: "app/env"
    }
  }, {
    when: "{{!exists('app/env/.recast-python312.json')}}",
    method: "shell.run",
    params: {
      venv: "app/env",
      venv_python: "3.12",
      message: "python -m server.setup --all"
    },
    next: null
  }, {
    when: "{{exists('app/env/.recast-python312.json')}}",
    method: "shell.run",
    params: {
      venv: "app/env",
      venv_python: "3.12",
      message: "python -m server.setup"
    }
  }]
}
