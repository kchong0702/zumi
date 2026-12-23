use std::time::Duration;

use validator::ValidationError;

pub(super) fn positive(duration: &Duration) -> Result<(), ValidationError> {
    if duration.is_zero() {
        return Err(
            ValidationError::new("positive").with_message("must be longer than zero".into())
        );
    }
    Ok(())
}
