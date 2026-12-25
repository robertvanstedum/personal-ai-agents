"""Kafka client settings. Local broker: plain text. Amazon MSK: set KAFKA_AUTH=msk-iam."""
import os


def client_config(bootstrap, **extra):
    cfg = {"bootstrap.servers": bootstrap, **extra}
    if os.environ.get("KAFKA_AUTH") == "msk-iam":
        from aws_msk_iam_sasl_signer import MSKAuthTokenProvider

        region = os.environ.get("AWS_REGION", "us-east-1")

        def oauth_cb(_config):
            token, expiry_ms = MSKAuthTokenProvider.generate_auth_token(region)
            return token, expiry_ms / 1000

        cfg.update({"security.protocol": "SASL_SSL", "sasl.mechanisms": "OAUTHBEARER", "oauth_cb": oauth_cb})
    return cfg
