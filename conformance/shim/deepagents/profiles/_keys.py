from deepagents._blood import call


def validate_profile_key(key: str) -> None:
    return call("profiles.harness.validate_key", key=key)
