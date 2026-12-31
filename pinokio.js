module.exports = {
  version: "7.0",
  title: "Recast",
  description: "Face recognition and face swapping for pictures and videos. Runs on your own NVIDIA graphics card.",
  icon: "icon.png",
  menu: async (kernel, info) => {
    // The web page is built after the Python packages, so a stopped install does not count as installed.
    let python312Ready = info.exists("app/env/.recast-python312.json")
    let installed = info.exists("app/env/.recast-setup-state.json") &&
      python312Ready && info.exists("web/dist/index.html")
    let needsPython312 = info.exists("app/env/Scripts/python.exe") && !python312Ready
    let running = {
      install: info.running("install.js"),
      start: info.running("start.js"),
      update: info.running("update.js"),
      reset: info.running("reset.js")
    }
    // Update can be running setup, so look at it first.
    if (running.update) {
      return [{
        default: true,
        icon: "fa-solid fa-terminal",
        text: "Updating",
        href: "update.js",
      }]
    } else if (running.install) {
      return [{
        default: true,
        icon: "fa-solid fa-plug",
        text: "Installing",
        href: "install.js",
      }]
    } else if (running.reset) {
      return [{
        default: true,
        icon: "fa-solid fa-terminal",
        text: "Resetting",
        href: "reset.js",
      }]
    } else if (!installed) {
      return [{
        default: true,
        icon: "fa-solid fa-plug",
        text: needsPython312 ? "Install Python 3.12" : "Install",
        href: "install.js",
      }]
    } else if (running.start) {
      let local = info.local("start.js")
      let ready = typeof info.ready !== "function" || info.ready("start.js")
      if (ready && local && local.ready && local.url) {
        return [{
          default: true,
          icon: "fa-solid fa-rocket",
          text: "Open in Pinokio",
          href: local.url,
        }, {
          icon: "fa-solid fa-globe",
          text: "Open in browser",
          href: local.url,
          popout: true,
        }, {
          icon: "fa-solid fa-terminal",
          text: "Terminal",
          href: "start.js",
        }]
      }
      return [{
        default: true,
        icon: "fa-solid fa-rocket",
        text: "Starting Recast",
        href: "start.js",
      }]
    }
    return [{
      default: true,
      icon: "fa-solid fa-power-off",
      text: "Start",
      href: "start.js",
    }, {
      icon: "fa-solid fa-rotate",
      text: "Update",
      href: "update.js",
    }, {
      icon: "fa-solid fa-plug",
      text: "Install again",
      href: "install.js",
    }, {
      icon: "fa-regular fa-circle-xmark",
      text: "Reset",
      href: "reset.js",
      confirm: "Remove the installed packages? Your results, face sets, settings and downloaded models stay.",
    }]
  }
}
