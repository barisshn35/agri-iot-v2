Import("env")

import os
import shutil
from pathlib import Path

ROLES = ("field", "climate")
MODES = ("edge", "fog", "cloud")
TLS = ("off", "on")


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


def configure():
    project = Path(env["PROJECT_DIR"])
    define_text("AGRI_FIRMWARE_DIR", project.as_posix())
    if env.get("PIOPLATFORM") == "native":
        return
    role = chosen("NODE_ROLE", env.GetProjectOption("custom_node_role"), ROLES)
    tls = chosen("MQTT_TLS", env.GetProjectOption("custom_mqtt_tls"), TLS)
    mode = chosen("MODE", os.environ.get("AGRI_MODE") or env.GetProjectOption("custom_mode"), MODES)
    define_text("NODE_ROLE", role)
    define_text("MQTT_TLS", tls)
    define_text("MODE", mode)
    print(f"firmware: NODE_ROLE={role} MODE={mode} MQTT_TLS={tls}")
    provide_secrets(project)


configure()
