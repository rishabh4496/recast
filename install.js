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
        message: [
          "uv pip install torch==2.7.0 torchvision==0.22.0 --index-url https://download.pytorch.org/whl/cu128",
          "uv pip install app/vendor/insightface-0.7.3-cp310-cp310-win_amd64.whl -r app/requirements-engine.txt -r server/requirements.txt"
        ]
      }
    },
    {
      method: "shell.run",
      params: {
        path: "web",
        message: [
          "npm ci --no-audit --no-fund",
          "npm run build"
        ]
      }
    },
    {
      // downloads the models (about 1.2 GB, only what is missing) and checks that the engine starts
      method: "shell.run",
      params: {
        venv: "app/env",
        message: "python -m server --prepare"
      }
    }
  ]
}
