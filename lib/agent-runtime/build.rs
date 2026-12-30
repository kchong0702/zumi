use std::error::Error;

const PROTOS: &[&str] = &[
    "agent_runtime/v1/run_service.proto",
    "agent_runtime/v1/thread_service.proto",
    "agent_runtime/v1/checkpoint_service.proto",
    "agent_runtime/v1/worker_service.proto",
];

fn main() -> Result<(), Box<dyn Error>> {
    println!("cargo:rerun-if-changed=migrations");
    println!("cargo:rerun-if-changed=proto");

    let descriptors = protox::compile(PROTOS, ["proto"])?;

    tonic_prost_build::configure().compile_fds(descriptors)?;

    Ok(())
}
