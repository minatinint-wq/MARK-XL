"""Action-compatible entry point. Qt window creation is marshaled by JarvisUI."""
from __future__ import annotations

from actions.real_life_core import MODES, mode_name, voice_request


def vida_real(parameters=None, response=None, player=None, speak=None) -> str:
    params = parameters or {}
    if not isinstance(params, dict):
        return "Comando Vida Real inválido."
    action = str(params.get("action", "open")).lower().strip()
    if player is None or not hasattr(player, "control_real_life"):
        return "Abra Vida Real pela interface principal do Jarvis para iniciar a câmera."
    try:
        if action == "identify":
            kind = params.get("kind", "all")
            if kind not in {"all", "animal", "object", "vehicle"}:
                return "Escolha identificar animal, objeto ou veículo."
            if not callable(speak):
                return "A identificação por voz precisa do canal de fala ativo do Jarvis."
            player.control_real_life({"action": "identify", "mode": "vision", "kind": kind, "reply": speak})
            return "Identificação local solicitada; aguardando uma imagem recente."
        if action in {"close", "stop", "fechar", "parar"}:
            player.control_real_life({"action": "close"})
            return "Fechamento de Vida Real solicitado; a câmera será liberada."
        if action not in {"open", "start", "abrir", "scan"}:
            return "Use abrir, fechar ou escanear no Vida Real."
        mode = mode_name(params.get("mode", "cars" if action == "scan" else "vision"))
        target = params.get("target")
        if target is not None and target not in {"pt", "en", "es"}:
            return "Escolha tradução para português, inglês ou espanhol."
        player.control_real_life({"action": "open", "mode": mode, "target": target})
        return "Vida Real: " + MODES[mode] + ". A mesma câmera continua aberta ao trocar de modo."
    except ValueError:
        return "Esse modo ainda não existe no Vida Real."
