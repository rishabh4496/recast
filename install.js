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
      method: "shell.run",
      params: {
        venv: "app/env",
        venv_python: "3.10",  // the insightface wheel in app/vendor is made for Python 3.10
        message: "python -m server.setup --all"
      }
    }
  ]
}
