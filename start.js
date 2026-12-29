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
          event: "/Recast is running on http:\\/\\/127\\.0\\.0\\.1:\\d+/",
          done: true
        }]
      }
    },
    {
      method: "local.set",
      params: {
        ready: true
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
