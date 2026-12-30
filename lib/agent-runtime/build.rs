use std::error::Error;

const PROTOS: &[&str] = &[
    "agent_runtime/v1/runs.proto",
    "agent_runtime/v1/threads.proto",
    "agent_runtime/v1/worker.proto",
    "agent_runtime/v1/ends.proto",
    "agent_runtime/v1/checkpoints.proto",
];

fn main() -> Result<(), Box<dyn Error>> {
    println!("cargo:rerun-if-changed=migrations");
    println!("cargo:rerun-if-changed=proto");

    let descriptors = protox::compile(PROTOS, ["proto"])?;

    tonic_prost_build::configure().compile_fds(descriptors)?;

    Ok(())
}
