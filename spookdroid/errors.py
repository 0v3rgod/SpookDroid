"""Exceções amigáveis: a CLI captura SpookDroidError e mostra a mensagem."""


class SpookDroidError(Exception):
    """Erro esperado, exibido sem traceback."""


class EngineError(SpookDroidError):
    """Falha ao falar com o motor do emulador (AVD/Waydroid)."""


class AdbError(EngineError):
    """Falha em um comando adb."""


class DeviceError(SpookDroidError):
    """Dispositivo inexistente, duplicado ou em estado inválido."""


class InstallError(SpookDroidError):
    """Falha ao baixar, validar ou instalar um APK."""


class CatalogError(SpookDroidError):
    """Falha ao consultar um catálogo de apps (ex.: F-Droid)."""
