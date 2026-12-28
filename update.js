module.exports = {
  run: [{
    method: "shell.run",
    params: {
      // A line that starts with "Error:" stops the script. The ^ keeps that word out of the command itself, which Pinokio shows too.
      message: "git pull || echo Error^: the newest version could not be fetched, see the lines above"
    }
  }, {
    method: "shell.run",
    params: {
      venv: "app/env",
      venv_python: "3.10",
      message: "python -m server.setup"
    }
  }]
}
