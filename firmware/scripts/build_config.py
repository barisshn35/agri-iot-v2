Import("env")

import os
import shutil
from pathlib import Path

ROLES = ("field", "climate")
MODES = ("edge", "fog", "cloud")
TLS = ("off", "on")
RUNTIME = ("off", "on")


def chosen(name, value, allowed):
    if value not in allowed:
        print(f"error: {name}={value!r}, expected one of {', '.join(allowed)}")
        env.Exit(2)
    return value


def define_text(name, value):
    env.Append(CPPDEFINES=[(name, env.StringifyMacro(value))])


def provide_secrets(project):
    if (project / "include" / "secrets.h").exists():
        return
    generated = Path(env.subst("$BUILD_DIR")) / "generated"
    generated.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(project / "include" / "secrets.h.example", generated / "secrets.h")
    env.Prepend(CPPPATH=[str(generated)])
    print("warning: include/secrets.h is missing, building with the empty example, this firmware cannot join the field network")


def provide_calibration(project):
    if (project / "include" / "calibration.h").exists():
        return
    generated = Path(env.subst("$BUILD_DIR")) / "generated"
    generated.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(project / "include" / "calibration.h.example", generated / "calibration.h")
    env.Prepend(CPPPATH=[str(generated)])
    print("warning: include/calibration.h is missing, building with the example values, they are not measurements")


def configure():
    project = Path(env["PROJECT_DIR"])
    define_text("AGRI_FIRMWARE_DIR", project.as_posix())
    if env.get("PIOPLATFORM") == "native":
        return
    role = chosen("NODE_ROLE", env.GetProjectOption("custom_node_role"), ROLES)
    tls = chosen("MQTT_TLS", env.GetProjectOption("custom_mqtt_tls"), TLS)
    mode = chosen("MODE", os.environ.get("AGRI_MODE") or env.GetProjectOption("custom_mode"), MODES)
    runtime = chosen("RUNTIME_CONFIG", env.GetProjectOption("custom_runtime_config", "off"), RUNTIME)
    define_text("NODE_ROLE", role)
    define_text("MQTT_TLS", tls)
    define_text("MODE", mode)
    env.Append(CPPDEFINES=[("RUNTIME_CONFIG", 1 if runtime == "on" else 0)])
    print(f"firmware: NODE_ROLE={role} MODE={mode} MQTT_TLS={tls} RUNTIME_CONFIG={runtime}")
    provide_secrets(project)
    provide_calibration(project)


configure()
