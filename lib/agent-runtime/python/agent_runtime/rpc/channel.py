from pathlib import Path

import grpc


def open_channel(socket: Path, max_message_size: int) -> grpc.aio.Channel:
    """A channel to the runtime on the socket"""
    return grpc.aio.insecure_channel(
        f"unix://{socket}",
        options=[
            ("grpc.default_authority", "localhost"),
            ("grpc.max_send_message_length", max_message_size),
            ("grpc.max_receive_message_length", max_message_size),
        ],
    )
