"""Protocol response for transport tests without the native module."""


def handshake():
    return {
        "version": 1,
        "profile": "text-json-v1",
        "capabilities": ("sensitive-data-v20", "credential-detectors-v5", "personal-record-v1"),
    }
