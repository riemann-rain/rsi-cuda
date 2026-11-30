-- lean_status: unchecked (stage-2 placeholder; replace every <pinned> marker before use)
import Lake
open Lake DSL

package rsiLean

require mathlib from git "<pinned mathlib repository>" @ "<pinned 40-hex revision>"

lean_lib RsiLean where
  roots := #[`RsiLean.Common]
