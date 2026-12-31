import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from google.protobuf.compiler.plugin_pb2 import (
    CodeGeneratorRequest,
    CodeGeneratorResponse,
)
from google.protobuf.descriptor_pb2 import FileDescriptorSet
from grpc_tools import protoc

request = CodeGeneratorRequest.FromString(sys.stdin.buffer.read())

with TemporaryDirectory() as out:
    descriptors = Path(out, "descriptors.binpb")
    descriptors.write_bytes(
        FileDescriptorSet(file=request.proto_file).SerializeToString()
    )

    code = protoc.main(
        [
            "protoc",
            f"--descriptor_set_in={descriptors}",
            f"--grpc_python_out={out}",
            *request.file_to_generate,
        ]
    )
    if code:
        sys.exit(code)

    response = CodeGeneratorResponse(
        supported_features=CodeGeneratorResponse.FEATURE_PROTO3_OPTIONAL,
        file=[
            CodeGeneratorResponse.File(
                name=path.relative_to(out).as_posix(), content=path.read_text()
            )
            for path in Path(out).rglob("*.py")
        ],
    )

sys.stdout.buffer.write(response.SerializeToString())
