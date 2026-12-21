{
  "_comment": "Rendered by embedded-tool init_project.py. tool_root is the absolute path of the bundled assets/tool/; stages and scripts stay relative to it. Tokens {mode}/{adapter}/{config.*} are expanded later by verify.py at run time.",
  "project_name": "{@projectName}",
  "paths": {
    "tool_root": "{@toolRootAbs}"
  },
  "python": "{@pythonExe}",
  "defaults": {
    "mode": "{@modeDefault}",
    "adapter": "{@defaultAdapter}"
  },
  "configs": {
    "build": "{@configBuildAbs}",
    "flash": "{@configFlashAbs}",
    "rtt": "{@configRttAbs}"
  },
  "stages": [
    {
      "name": "build",
      "script": "build/build.py",
      "args": [
        "all",
        ["--mode", "{mode}"],
        ["--config", "{config.build}"]
      ]
    },
    {
      "name": "flash",
      "script": "flash/flash.py",
      "args": [
        ["--mode", "{mode}"],
        ["--adapter", "{adapter}"],
        ["--config", "{config.flash}"]
      ]
    },
    {
      "name": "rtt",
      "script": "rtt/rtt.py",
      "args": [
        "start",
        ["--mode", "{mode}"],
        ["--adapter", "{adapter}"],
        ["--port", "{port}"],
        ["--channel", "{channel}"],
        ["--config", "{config.rtt}"],
        ["--log", "{log}"]
      ]
    }
  ]
}
