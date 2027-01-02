use sqlx::{
    Decode, Encode, Postgres, Type,
    encode::IsNull,
    error::BoxDynError,
    postgres::{PgArgumentBuffer, PgHasArrayType, PgTypeInfo, PgValueRef},
};
use uuid::Uuid;

use crate::domain::{CancelReason, MultitaskStrategy, RunId, RunStatus, ThreadId, ThreadStatus};

macro_rules! uuid_column {
    ($id:ty) => {
        impl Type<Postgres> for $id {
            fn type_info() -> PgTypeInfo {
                <Uuid as Type<Postgres>>::type_info()
            }
        }

        impl PgHasArrayType for $id {
            fn array_type_info() -> PgTypeInfo {
                <Uuid as PgHasArrayType>::array_type_info()
            }
        }

        impl Encode<'_, Postgres> for $id {
            fn encode_by_ref(&self, buf: &mut PgArgumentBuffer) -> Result<IsNull, BoxDynError> {
                Uuid::from(*self).encode_by_ref(buf)
            }
        }

        impl Decode<'_, Postgres> for $id {
            fn decode(value: PgValueRef<'_>) -> Result<Self, BoxDynError> {
                Uuid::decode(value).map(Self::from)
            }
        }
    };
}

macro_rules! text_column {
    ($name:ty { $($variant:ident => $text:literal),+ $(,)? }) => {
        impl Type<Postgres> for $name {
            fn type_info() -> PgTypeInfo {
                <str as Type<Postgres>>::type_info()
            }

            fn compatible(ty: &PgTypeInfo) -> bool {
                <str as Type<Postgres>>::compatible(ty)
            }
        }

        impl PgHasArrayType for $name {
            fn array_type_info() -> PgTypeInfo {
                <&str as PgHasArrayType>::array_type_info()
            }

            fn array_compatible(ty: &PgTypeInfo) -> bool {
                <&str as PgHasArrayType>::array_compatible(ty)
            }
        }

        impl Encode<'_, Postgres> for $name {
            fn encode_by_ref(&self, buf: &mut PgArgumentBuffer) -> Result<IsNull, BoxDynError> {
                let text = match self {
                    $(Self::$variant => $text,)+
                };

                <&str as Encode<Postgres>>::encode(text, buf)
            }
        }

        impl Decode<'_, Postgres> for $name {
            fn decode(value: PgValueRef<'_>) -> Result<Self, BoxDynError> {
                match <&str as Decode<Postgres>>::decode(value)? {
                    $($text => Ok(Self::$variant),)+
                    text => Err(format!("{text:?} is not a {}", stringify!($name)).into()),
                }
            }
        }
    };
}

uuid_column!(RunId);
uuid_column!(ThreadId);

text_column!(RunStatus {
    Queued => "queued",
    Pending => "pending",
    Running => "running",
    Success => "success",
    Error => "error",
    Interrupted => "interrupted",
    Cancelled => "cancelled",
});

text_column!(MultitaskStrategy {
    Reject => "reject",
    Enqueue => "enqueue",
    Steer => "steer",
    Interrupt => "interrupt",
});

text_column!(CancelReason {
    Requested => "requested",
    Superseded => "superseded",
    Taken => "taken",
});

text_column!(ThreadStatus {
    Idle => "idle",
    Busy => "busy",
    Interrupted => "interrupted",
    Deleted => "deleted",
});
