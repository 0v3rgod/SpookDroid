"""Registro persistente de dispositivos e metadados de apps instalados."""

from __future__ import annotations

from .config import Paths
from .errors import DeviceError
from .models import Device
from .util import read_json, utcnow, write_json_atomic


class Registry:
    def __init__(self, paths: Paths):
        self.paths = paths
        self.devices: dict[str, Device] = {}
        self.meta: dict[str, dict] = {}
        self.load()

    # ------------------------------------------------------------------ load
    def load(self) -> None:
        data = read_json(self.paths.devices_file)
        if not data:
            return
        if not isinstance(data, dict):
            raise DeviceError(f"registro inválido em {self.paths.devices_file}")
        self.devices = {}
        for name, raw in (data.get("devices") or {}).items():
            try:
                dev = Device.from_dict(raw)
            except (KeyError, TypeError) as exc:
                raise DeviceError(f"registro de dispositivo inválido ({name}): {exc}") from exc
            self.devices[dev.name] = dev
        self.meta = dict(data.get("meta") or {})

    def save(self) -> None:
        write_json_atomic(
            self.paths.devices_file,
            {
                "version": 1,
                "devices": {name: dev.to_dict() for name, dev in self.devices.items()},
                "meta": self.meta,
            },
        )

    # -------------------------------------------------------------- devices
    def add(self, device: Device, replace: bool = False) -> None:
        if device.name in self.devices and not replace:
            raise DeviceError(f"já existe um dispositivo chamado '{device.name}'")
        self.devices[device.name] = device
        self.save()

    def get(self, name: str) -> Device:
        try:
            return self.devices[name]
        except KeyError:
            known = ", ".join(self.devices) or "nenhum"
            raise DeviceError(f"dispositivo '{name}' não existe (disponíveis: {known})") from None

    def remove(self, name: str) -> None:
        self.get(name)
        del self.devices[name]
        self.save()

    def names(self) -> list[str]:
        return list(self.devices)

    # ----------------------------------------------------------------- meta
    def set_meta(self, package: str, **values) -> None:
        entry = dict(self.meta.get(package) or {})
        entry.update({k: v for k, v in values.items() if v is not None})
        entry["updated_at"] = utcnow()
        self.meta[package] = entry
        self.save()

    def get_meta(self, package: str) -> dict:
        return dict(self.meta.get(package) or {})
