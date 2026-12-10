/// Why the config could not be loaded.
#[derive(Debug, thiserror::Error)]
pub enum Error {
    #[error("could not read .env: {0}")]
    Dotenv(#[from] dotenvy::Error),
    #[error("{0}")]
    Figment(#[from] Box<figment::Error>),
    #[error("{}", .0.join("; "))]
    Contradictory(Vec<&'static str>),
}
