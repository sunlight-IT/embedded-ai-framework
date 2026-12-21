{
  "_comment": "Rendered by embedded-tool init_project.py. projectRoot is absolute, so the bundled memory.py resolves ELF/MAP/LD against the target project rather than the skill directory.",
  "schemaVersion": 1,
  "projectRoot": "{@projectRootAbs}",
  "memoryRegions": "{@memoryRegions}",
  "firmware": {
    "mode": "{@modeDefault}",
    "modes": "{@modesMemory}",
    "linkerScript": "{@linkerScriptAbs}",
    "allowPartialImage": false
  },
  "connection": {
    "backend": "{@backend}",
    "adapter": "{@defaultAdapter}"
  },
  "probes": "{@probes}",
  "backends": {
    "openocd": {
      "executable": "{@openocdExecutable}",
      "searchPaths": "{@openocdSearchPaths}",
      "targetConfig": "{@targetConfig}",
      "interfaceConfigs": "{@interfaceConfigs}",
      "tclPort": "{@tclPort}",
      "telnetPort": "{@telnetPort}",
      "assumeRunningAfterInit": true
    },
    "pyocd": {
      "pythonExecutable": "{@pythonExe}",
      "target": "{@pyocdTarget}",
      "probeTypes": "{@probeTypes}",
      "connectMode": "attach",
      "resumeOnDisconnect": false,
      "vectorCatch": "preserve",
      "memoryCache": false,
      "registerCache": false
    }
  },
  "gdb": {
    "executable": "{@gdbExecutable}",
    "port": "{@gdbPort}"
  },
  "session": {
    "haltPolicy": "snapshot",
    "readMode": "halt",
    "startupTimeoutMs": 10000,
    "commandTimeoutMs": 10000,
    "cleanupTimeoutMs": 3000,
    "maxReadBytes": 4096,
    "maxBatchRequests": 256
  },
  "output": {
    "format": "json"
  },
  "defaults": {
    "profiles": "{@memoryDefaultProfiles}"
  },
  "profiles": "{@memoryProfiles}"
}
