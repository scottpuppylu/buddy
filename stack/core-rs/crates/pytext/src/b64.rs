use base64::Engine;
use base64::alphabet::STANDARD;
use base64::engine::{DecodePaddingMode, GeneralPurpose, GeneralPurposeConfig};

const ENGINE: GeneralPurpose = GeneralPurpose::new(
    &STANDARD,
    GeneralPurposeConfig::new()
        .with_decode_allow_trailing_bits(true)
        .with_decode_padding_mode(DecodePaddingMode::RequireNone),
);

/// `base64.b64decode(text)`; `None` is its `ValueError`.
///
/// Python skips every character outside the alphabet, stops at the padding that completes a group, and only then
/// complains when characters are missing.
pub fn b64decode(text: &str) -> Option<Vec<u8>> {
    if !text.is_ascii() {
        return None;
    }
    let (mut data, mut pads, mut complete) = (Vec::with_capacity(text.len()), 0, false);
    for b in text.bytes() {
        if b == b'=' {
            if data.len() % 4 >= 2 {
                pads += 1;
                if data.len() % 4 + pads >= 4 {
                    complete = true;
                    break;
                }
            }
        } else if b.is_ascii_alphanumeric() || b == b'+' || b == b'/' {
            data.push(b);
            pads = 0;
        }
    }
    if !complete && data.len() % 4 != 0 {
        return None;
    }
    ENGINE.decode(data).ok()
}
