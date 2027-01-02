import logging
from .base_action_handler import BaseActionHandler
from typing import Dict, Any

logger = logging.getLogger(__name__)

import json
import os

class ConsultarPuntosDeInteresActionHandler(BaseActionHandler):
    def execute(self, action_data: Dict[str, Any]) -> Dict[str, Any]:
        logger.info(
            "Executing ConsultarPuntosDeInteresActionHandler supplied_fields=%s",
            sorted(map(str, action_data)),
        )

        # Cargar el mapeo de palabras clave a categorías
        try:
            with open("data/municipios/default/puntos_de_interes.json", "r", encoding="utf-8") as f:
                puntos_de_interes = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            puntos_de_interes = {}

        # Determinar la categoría de la consulta
        categoria = "puntos de interes"
        for cat, keywords in puntos_de_interes.items():
            if any(keyword in action_data.get("descripcion", "").lower() for keyword in keywords):
                categoria = cat
                break

        from services.config_loader import cargar_configuracion_municipio

        municipio_id = self.context.get("user_obj").municipio_id if self.context.get("user_obj") else "default"
        config_municipio = cargar_configuracion_municipio(municipio_id, "config.json")

        ubicacion = (
            self.context.get("ubicacion_usuario")
            or (config_municipio or {}).get("ciudad")
            or (self.context.get("municipio_config_actual") or {}).get("ciudad")
            or ""
        )
        if not ubicacion:
            return {
                "success": True,
                "message_to_user": "Decime en qué barrio o dirección estás y te muestro los lugares cercanos.",
                "data": {"categoria": categoria, "ubicacion": None},
            }

        # Por ahora, devolvemos una respuesta predefinida con un link a Google Maps.
        # Más adelante, se puede mejorar para que busque en la base de datos.
        message_to_user = f"Aquí tienes una lista de {categoria} cerca de {ubicacion}: [Ver en Google Maps](https://www.google.com/maps/search/{categoria}+{ubicacion})"

        if config_municipio:
            if "telefono" in config_municipio:
                message_to_user += f"\nTambién podés llamar al {config_municipio['telefono']}."
            if "web" in config_municipio:
                message_to_user += f"\nO visitar el sitio web: {config_municipio['web']}"

        return {
            "success": True,
            "message_to_user": message_to_user,
            "data": {"categoria": categoria, "ubicacion": ubicacion}
        }
