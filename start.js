module.exports = {
  daemon: true,
  run: [
    {
      method: "local.set",
      params: {
        port: "{{port}}"
      }
    },
    {
      method: "local.set",
      params: {
        url: "http://127.0.0.1:{{local.port}}"
      }
    },
    {
      method: "shell.run",
      params: {
        venv: "app/env",
        message: "python -m server --port {{local.port}}",
        on: [{
          event: "/RECAST_READY_URL=(http:\\/\\/127\\.0\\.0\\.1:\\d+)/",
          done: true
        }]
      }
    },
    {
      method: "web.open",
      params: {
        uri: "{{local.url}}",
        target: "_top"
      }
    }
  ]
}
