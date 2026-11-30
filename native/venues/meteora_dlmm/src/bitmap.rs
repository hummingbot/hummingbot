//! Ported from @meteora-ag/dlmm 1.7.5 (ISC, see LICENSE-THIRD-PARTY),
//! `helpers/binArray.ts` and `helpers/derive.ts`: bin arrays, the pool's
//! bitmap and its extension, and the program addresses derived from them.

use anchor_lang::prelude::{AccountMeta, Pubkey};
use condor_tx_core::{Error, Result};

use crate::dlmm::accounts::{BinArrayBitmapExtension, LbPair};
use crate::{
    BIN_ARRAY_BITMAP_SIZE, EXTENSION_BINARRAY_BITMAP_SIZE, MAX_BIN_PER_ARRAY, POSITION_MAX_LENGTH,
    PROGRAM_ID,
};

/// The most bin arrays a range read at once may cover: the widest position,
/// plus one where it straddles two arrays. (Condor's own addition.)
pub const MAX_BIN_ARRAYS_COVERED: i64 = (POSITION_MAX_LENGTH / MAX_BIN_PER_ARRAY + 1) as i64;

/// `binIdToBinArrayIndex`: floor(bin_id / 70).
pub fn bin_id_to_bin_array_index(bin_id: i32) -> i32 {
    bin_id.div_euclid(MAX_BIN_PER_ARRAY)
}

/// `getBinArrayLowerUpperBinId`.
pub fn bin_array_lower_upper_bin_id(index: i32) -> (i32, i32) {
    let lower = index * MAX_BIN_PER_ARRAY;
    (lower, lower + MAX_BIN_PER_ARRAY - 1)
}

/// `isBinIdWithinBinArray`.
pub fn is_bin_id_within_bin_array(bin_id: i32, index: i32) -> bool {
    let (lower, upper) = bin_array_lower_upper_bin_id(index);
    (lower..=upper).contains(&bin_id)
}

/// `internalBitmapRange`.
pub fn internal_bitmap_range() -> (i32, i32) {
    (-BIN_ARRAY_BITMAP_SIZE, BIN_ARRAY_BITMAP_SIZE - 1)
}

/// `extensionBitmapRange`.
pub fn extension_bitmap_range() -> (i32, i32) {
    (
        -BIN_ARRAY_BITMAP_SIZE * (EXTENSION_BINARRAY_BITMAP_SIZE + 1),
        BIN_ARRAY_BITMAP_SIZE * (EXTENSION_BINARRAY_BITMAP_SIZE + 1) - 1,
    )
}

/// `isOverflowDefaultBinArrayBitmap`: the pool's own bitmap does not cover it.
pub fn is_overflow_default_bin_array_bitmap(index: i32) -> bool {
    let (min, max) = internal_bitmap_range();
    index > max || index < min
}

/// `deriveBinArray`.
pub fn bin_array_key(pair: &Pubkey, index: i64) -> Pubkey {
    Pubkey::find_program_address(
        &[b"bin_array", pair.as_ref(), &index.to_le_bytes()],
        &PROGRAM_ID,
    )
    .0
}

/// `deriveBinArrayBitmapExtension`.
pub fn bitmap_extension_key(pair: &Pubkey) -> Pubkey {
    Pubkey::find_program_address(&[b"bitmap", pair.as_ref()], &PROGRAM_ID).0
}

/// `deriveEventAuthority`.
pub fn event_authority() -> Pubkey {
    Pubkey::find_program_address(&[b"__event_authority"], &PROGRAM_ID).0
}

/// `getBinArrayIndexesCoverage`: every bin array from the lower bin's to the upper's.
pub fn bin_array_indexes_coverage(lower_bin_id: i32, upper_bin_id: i32) -> Vec<i32> {
    (bin_id_to_bin_array_index(lower_bin_id)..=bin_id_to_bin_array_index(upper_bin_id)).collect()
}

/// [`bin_array_indexes_coverage`] of a range the caller named, refused when
/// it is upside down or wider than [`MAX_BIN_ARRAYS_COVERED`] bin arrays
/// (Condor's own addition: an extreme range would list billions of arrays).
pub fn bin_array_indexes_bounded(lower_bin_id: i32, upper_bin_id: i32) -> Result<Vec<i32>> {
    if upper_bin_id < lower_bin_id {
        return Err(Error::new(format!(
            "the bin range {lower_bin_id}..{upper_bin_id} is upside down"
        )));
    }
    let arrays = i64::from(bin_id_to_bin_array_index(upper_bin_id))
        - i64::from(bin_id_to_bin_array_index(lower_bin_id))
        + 1;
    if arrays > MAX_BIN_ARRAYS_COVERED {
        return Err(Error::new(format!(
            "the bin range {lower_bin_id}..{upper_bin_id} spans {arrays} bin arrays; at most \
             {MAX_BIN_ARRAYS_COVERED} (a position is at most {POSITION_MAX_LENGTH} bins)"
        )));
    }
    Ok(bin_array_indexes_coverage(lower_bin_id, upper_bin_id))
}

/// `getBinArrayAccountMetasCoverage`: those bin arrays, writable.
pub fn bin_array_metas_coverage(
    lower_bin_id: i32,
    upper_bin_id: i32,
    pair: &Pubkey,
) -> Vec<AccountMeta> {
    bin_array_indexes_coverage(lower_bin_id, upper_bin_id)
        .into_iter()
        .map(|index| AccountMeta::new(bin_array_key(pair, index.into()), false))
        .collect()
}

fn bit(words: &[u64], index: usize) -> bool {
    words
        .get(index / 64)
        .is_some_and(|word| word & (1u64 << (index % 64)) != 0)
}

/// `findSetBit`: the first bin array between `start` and `end` (either
/// direction, inclusive) the extension marks as holding liquidity.
fn find_set_bit(start: i32, end: i32, ext: &BinArrayBitmapExtension) -> Result<Option<i32>> {
    let lookup = |i: i32| -> Result<bool> {
        let (array_offset, bitmap_offset) = if i > 0 {
            (i % BIN_ARRAY_BITMAP_SIZE, i / BIN_ARRAY_BITMAP_SIZE - 1)
        } else {
            (
                -(i + 1) % BIN_ARRAY_BITMAP_SIZE,
                -(i + 1) / BIN_ARRAY_BITMAP_SIZE - 1,
            )
        };
        let words = if i > 0 {
            &ext.positive_bin_array_bitmap
        } else {
            &ext.negative_bin_array_bitmap
        };
        let chunk = usize::try_from(bitmap_offset)
            .ok()
            .and_then(|o| words.get(o))
            .ok_or_else(|| Error::new(format!("bin array {i} is outside the bitmap extension")))?;
        Ok(bit(
            chunk,
            usize::try_from(array_offset).unwrap_or(usize::MAX),
        ))
    };
    if start <= end {
        for i in start..=end {
            if lookup(i)? {
                return Ok(Some(i));
            }
        }
    } else {
        for i in (end..=start).rev() {
            if lookup(i)? {
                return Ok(Some(i));
            }
        }
    }
    Ok(None)
}

/// The pool's own 1024-bit bitmap: is bin array `index` (inside its range) set.
fn internal_bit(lb_pair: &LbPair, index: i32) -> bool {
    let offset = index + BIN_ARRAY_BITMAP_SIZE;
    usize::try_from(offset).is_ok_and(|o| bit(&lb_pair.bin_array_bitmap, o))
}

/// `findNextBinArrayIndexWithLiquidity`: from the bin array holding
/// `active_id`, the nearest one in the swap's direction that holds liquidity.
pub fn next_bin_array_index_with_liquidity(
    swap_for_y: bool,
    active_id: i32,
    lb_pair: &LbPair,
    ext: Option<&BinArrayBitmapExtension>,
) -> Result<Option<i32>> {
    let (lower_internal, upper_internal) = internal_bitmap_range();
    let mut start = bin_id_to_bin_array_index(active_id);
    loop {
        if is_overflow_default_bin_array_bitmap(start) {
            let Some(ext) = ext else {
                return Ok(None);
            };
            let (min_index, max_index) = extension_bitmap_range();
            if start < 0 {
                if swap_for_y {
                    return find_set_bit(start, min_index, ext);
                }
                match find_set_bit(start, -BIN_ARRAY_BITMAP_SIZE - 1, ext)? {
                    Some(index) => return Ok(Some(index)),
                    None => start = -BIN_ARRAY_BITMAP_SIZE,
                }
            } else {
                if !swap_for_y {
                    return find_set_bit(start, max_index, ext);
                }
                match find_set_bit(start, BIN_ARRAY_BITMAP_SIZE, ext)? {
                    Some(index) => return Ok(Some(index)),
                    None => start = BIN_ARRAY_BITMAP_SIZE - 1,
                }
            }
        } else if swap_for_y {
            // The most significant set bit at or below `start`.
            match (lower_internal..=start)
                .rev()
                .find(|&i| internal_bit(lb_pair, i))
            {
                Some(index) => return Ok(Some(index)),
                None => start = lower_internal - 1,
            }
        } else {
            match (start..=upper_internal).find(|&i| internal_bit(lb_pair, i)) {
                Some(index) => return Ok(Some(index)),
                None => start = upper_internal + 1,
            }
        }
    }
}

/// `getBinArrayForSwap`'s addresses: up to `count` bin arrays with liquidity,
/// nearest first, in the swap's direction.
pub fn bin_arrays_for_swap(
    pair: &Pubkey,
    lb_pair: &LbPair,
    ext: Option<&BinArrayBitmapExtension>,
    swap_for_y: bool,
    count: usize,
) -> Result<Vec<Pubkey>> {
    let mut keys: Vec<Pubkey> = Vec::new();
    let mut active = lb_pair.active_id;
    while keys.len() < count {
        let Some(index) = next_bin_array_index_with_liquidity(swap_for_y, active, lb_pair, ext)?
        else {
            break;
        };
        let key = bin_array_key(pair, index.into());
        if !keys.contains(&key) {
            keys.push(key);
        }
        let (lower, upper) = bin_array_lower_upper_bin_id(index);
        active = if swap_for_y { lower - 1 } else { upper + 1 };
    }
    Ok(keys)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_negative_bin_is_in_the_array_below_zero() {
        assert_eq!(bin_id_to_bin_array_index(-1), -1);
        assert_eq!(bin_id_to_bin_array_index(-70), -1);
        assert_eq!(bin_id_to_bin_array_index(-71), -2);
        assert_eq!(bin_id_to_bin_array_index(69), 0);
        assert_eq!(bin_id_to_bin_array_index(70), 1);
        assert_eq!(bin_array_lower_upper_bin_id(-2), (-140, -71));
    }

    #[test]
    fn coverage_spans_the_arrays_between() {
        assert_eq!(bin_array_indexes_coverage(-5331, -5262), vec![-77, -76]);
        assert_eq!(bin_array_indexes_coverage(0, 69), vec![0]);
    }

    #[test]
    fn a_range_read_at_once_is_bounded() {
        assert_eq!(
            bin_array_indexes_bounded(-5331, -5262).unwrap(),
            vec![-77, -76]
        );
        // The widest position, straddling one more array than it fills.
        let widest = bin_array_indexes_bounded(35, 35 + POSITION_MAX_LENGTH - 1).unwrap();
        assert_eq!(widest.len() as i64, MAX_BIN_ARRAYS_COVERED);
        assert!(bin_array_indexes_bounded(0, POSITION_MAX_LENGTH + 70).is_err());
        assert!(bin_array_indexes_bounded(i32::MIN, i32::MAX).is_err());
        assert!(bin_array_indexes_bounded(5, 4).is_err());
    }
}
