use serde::Deserialize;
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub(super) struct Refresh {
    pub(super) user_id: Uuid,
    pub(super) source_id: Uuid,
}

#[cfg(test)]
mod tests {
    use serde_json::{Map, Value};
    use uuid::Uuid;

    use super::Refresh;

    #[test]
    fn reads_what_the_schema_requires() {
        let schema: Value = serde_json::from_str(include_str!(
            "../../../../lib/nats/citations.refresh.schema.json"
        ))
        .unwrap();

        let message: Map<String, Value> = schema["required"]
            .as_array()
            .unwrap()
            .iter()
            .zip(1_u128..)
            .map(|(name, id)| {
                let id = Uuid::from_u128(id).to_string();
                (name.as_str().unwrap().to_owned(), id.into())
            })
            .collect();

        let refresh: Refresh = serde_json::from_value(message.clone().into()).unwrap();

        assert_eq!(message["userId"], refresh.user_id.to_string());
        assert_eq!(message["sourceId"], refresh.source_id.to_string());
    }
}
