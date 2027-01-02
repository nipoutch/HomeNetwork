"""Tout ce que HomeNetwork demande à systemd, et rien d'autre : c'est le seul module qui connaît systemctl, journalctl et systemd-run.

  - Service  : démarrer, arrêter, redémarrer un service, connaître son état, lire son journal ;
  - detached : lancer un programme qui survit à l'arrêt de HomeNetwork (mise à jour, import) ;
  - outside  : lancer une installation hors de HomeNetwork, et attendre sa fin.

Les autres modules disent ce qu'ils veulent, jamais avec quelle commande. Pour faire tourner HomeNetwork sans systemd (dans un conteneur,
par exemple), c'est donc ici qu'il faudrait agir. tests/test_system.py vérifie qu'aucun appel ne s'échappe ailleurs.

Les noms des programmes viennent des réglages (« systemctl », « journalctl », « systemd_run ») : les tests y mettent des imitations.
"""
from __future__ import annotations

import os
import subprocess

from .lang import T, reason


def run(cmd: list[str], timeout: int = 30) -> tuple[int, str]:
    """Lance une commande (sans shell) et renvoie (code retour, sortie)."""
    env = {**os.environ, "LC_ALL": "C.UTF-8", "LANG": "C.UTF-8"}
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout, env=env)
        return p.returncode, p.stdout.decode("utf-8", "replace").strip()
    except FileNotFoundError:
        return 127, T("Commande introuvable : {0}", cmd[0])
    except PermissionError:
        return 126, T("Exécution interdite : {0}", cmd[0])
    except subprocess.TimeoutExpired:
        return 124, T("{0} n'a pas répondu en {1} s", ' '.join(cmd), timeout)
    except OSError as e:                       # plus de mémoire, programme d'une autre architecture…
        return 126, f"{cmd[0]} : {reason(e)}"


class Service:
    """Un service du système. Les actions renvoient (code retour, sortie) : 0 si tout va bien."""

    def __init__(self, settings: dict, name: str):
        self.s, self.name = settings, name

    def _ctl(self, *args: str, timeout: int = 30) -> tuple[int, str]:
        return run([self.s["systemctl"], *args, self.name], timeout)

    # -- actions ----------------------------------------------------------------

    def start(self) -> tuple[int, str]:
        return self._ctl("start")

    def stop(self) -> tuple[int, str]:
        return self._ctl("stop")

    def restart(self) -> tuple[int, str]:
        return self._ctl("restart")

    def forgive(self) -> None:
        """Oublie les échecs passés : sans cela, systemd refuse plus de cinq démarrages en dix secondes."""
        self._ctl("reset-failed")

    def enable(self) -> tuple[int, str]:
        """Le service démarrera avec la machine."""
        return self._ctl("enable")

    def disable(self) -> tuple[int, str]:
        return self._ctl("disable")

    # -- état -------------------------------------------------------------------

    def active(self) -> bool:
        return self._ctl("is-active", "--quiet")[0] == 0

    def enabled(self) -> bool:
        return self._ctl("is-enabled", "--quiet")[0] == 0

    def state(self) -> tuple[str, float]:
        """État (« active », « inactive », « failed »…, « unknown » s'il est illisible) et moment du démarrage, sur l'horloge time.monotonic(). 0 si inconnu."""
        _, out = run([self.s["systemctl"], "show", self.name, "-p", "ActiveState", "-p", "SubState", "-p", "ActiveEnterTimestampMonotonic", "-p", "MainPID"])
        props = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
        began = props.get("ActiveEnterTimestampMonotonic", "0")
        return props.get("ActiveState", "unknown"), int(began) / 1e6 if began.isdigit() else 0.0

    def definition(self, timeout: int = 30) -> str:
        """Comment le système lance ce service, pour le diagnostic."""
        return self._ctl("cat", timeout=timeout)[1]

    def journal(self, lines: int, dates: bool = True, timeout: int = 30) -> str:
        return run([self.s["journalctl"], "-u", self.name, "-n", str(lines), "--no-pager", "-o", "short-iso" if dates else "cat"], timeout)[1]


def dnsmasq(settings: dict) -> Service:
    return Service(settings, settings["service"])


def interface(settings: dict) -> Service:
    """HomeNetwork lui-même."""
    return Service(settings, settings["app_service"])


def reload(settings: dict) -> None:
    """À faire après avoir changé le fichier qui décrit un service."""
    run([settings["systemctl"], "daemon-reload"])


def detached(settings: dict, name: str, folder: str, *cmd: str) -> tuple[int, str]:
    """Lance un programme séparé, depuis ce dossier, sans l'attendre : il peut arrêter HomeNetwork sans s'arrêter avec lui."""
    return run([settings["systemd_run"], "--collect", "--quiet", f"--unit={name}", f"--property=WorkingDirectory={folder}", *cmd])


def outside(settings: dict, name: str, env: dict[str, str], *cmd: str, timeout: int = 600) -> tuple[int, str]:
    """Lance un programme séparé et attend sa fin : si HomeNetwork s'arrêtait au milieu, il irait quand même au bout."""
    return run([settings["systemd_run"], "--quiet", "--wait", "--collect", "--pipe", f"--unit={name}", *(f"--setenv={k}={v}" for k, v in env.items()), *cmd], timeout)


def virtualisation() -> str:
    """« lxc », « kvm », « docker », « none »…"""
    return run(["systemd-detect-virt"], 8)[1]
