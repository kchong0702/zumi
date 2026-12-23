mod error;

use aes_gcm::{
    Aes256Gcm, KeyInit, Nonce,
    aead::{Aead, Payload},
};

pub(crate) use error::SealError;

use crate::config::OfflineTokenEncryptionKey;

#[derive(Clone)]
pub(crate) struct Vault(Aes256Gcm);

impl Vault {
    pub(crate) fn new(key: &OfflineTokenEncryptionKey) -> Self {
        Self(Aes256Gcm::new(&key.0.into()))
    }

    pub(crate) fn seal(
        &self,
        owner: &[u8],
        secret: &str,
    ) -> Result<(Vec<u8>, [u8; 12]), SealError> {
        let nonce: [u8; 12] = rand::random();

        let ciphertext = self
            .0
            .encrypt(
                &Nonce::from(nonce),
                Payload {
                    msg: secret.as_bytes(),
                    aad: owner,
                },
            )
            .map_err(|_| SealError)?;

        Ok((ciphertext, nonce))
    }

    pub(crate) fn open(&self, owner: &[u8], ciphertext: &[u8], nonce: &[u8]) -> Option<String> {
        let nonce = <[u8; 12]>::try_from(nonce).ok()?;

        let plain = self
            .0
            .decrypt(
                &Nonce::from(nonce),
                Payload {
                    msg: ciphertext,
                    aad: owner,
                },
            )
            .ok()?;

        String::from_utf8(plain).ok()
    }
}
