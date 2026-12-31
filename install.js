module.exports = {
  requires: {
    bundle: "ai"
  },
  run: [
    {
      when: "{{platform !== 'win32' || gpu !== 'nvidia'}}",
      method: "notify",
      params: {
        html: "Recast needs Windows and an NVIDIA graphics card."
      },
      next: null
    },
    {
      // Check disk, Node, npm and ffmpeg before replacing an existing app/env.
      // This uses only the current Python standard library and writes no setup markers.
      method: "shell.run",
      params: {
        venv: "app/env",
        venv_python: "3.12",
        message: "python -m server.setup --preflight"
      }
    },
    {
      // Pinokio activates an existing venv even when venv_python changes.
      // Rebuild only the package environment; models and user data are separate.
      method: "fs.rm",
      params: {
        path: "app/env"
      }
    },
    {
      method: "shell.run",
      params: {
        venv: "app/env",
        venv_python: "3.12",  // Python 3.12 is supported; the matching InsightFace wheel is vendored
        message: "python -m server.setup --all"
      }
    }
  ]
}
