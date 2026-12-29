module.exports = {
  daemon: true,
  run: [
    {
      method: "shell.run",
      params: {
        venv: "app/env",
        message: "python -m server",  // takes the next free port by itself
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
      method: "web.open",
      params: {
        uri: "{{input.event[1]}}",
        target: "_top"
      }
    }
  ]
}
