module.exports = {
  daemon: true,
  run: [
    {
      method: "local.set",
      params: {
        port: "{{port}}",
        ready: false
      }
    },
    {
      method: "shell.run",
      params: {
        venv: "app/env",
        message: "python -m server --port {{local.port}}",
        on: [{
          event: "/(http:\\/\\/[0-9.:]+)/",
          done: true
        }]
      }
    },
    {
      method: "local.set",
      params: {
        url: "{{input.event[1]}}"
      }
    },
    {
      method: "local.set",
      params: {
        ready: true
      }
    }
  ]
}
