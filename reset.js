// Removes what install.js made. Models, results, face sets and settings stay.
module.exports = {
  run: [{
    method: "fs.rm",
    params: {
      path: "app/env"
    }
  }, {
    method: "fs.rm",
    params: {
      path: "web/node_modules"
    }
  }, {
    method: "fs.rm",
    params: {
      path: "web/dist"
    }
  }, {
    method: "fs.rm",
    params: {
      path: "app/optional/tensorrt-rtx"
    }
  }]
}
