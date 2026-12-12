"""Shared construction of a configured (but unconnected) MQTT client."""

import logging

import paho.mqtt.client as mqtt

LOG = logging.getLogger(__name__)


def make_client(mqtt_cfg: dict, client_id: str) -> mqtt.Client:
    """Build a client with the credentials and TLS settings from the config."""
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
    if mqtt_cfg.get("username"):
        client.username_pw_set(mqtt_cfg["username"], mqtt_cfg.get("password", ""))
    tls_cfg = mqtt_cfg.get("tls", {})
    if tls_cfg.get("enabled"):
        import ssl

        client.tls_set(
            ca_certs=tls_cfg.get("ca_certs"),
            certfile=tls_cfg.get("certfile"),
            keyfile=tls_cfg.get("keyfile"),
            cert_reqs=ssl.CERT_NONE if tls_cfg.get("insecure") else ssl.CERT_REQUIRED,
            tls_version=ssl.PROTOCOL_TLS_CLIENT,
        )
        if tls_cfg.get("insecure"):
            client.tls_insecure_set(True)
        LOG.info("MQTT TLS enabled")
    return client
