-- lean_check: lake_build (Lake project file; the Lean workflow fills the <pinned> markers in a copy and builds RsiLean there)
import Lake
open Lake DSL

package rsiLean

require mathlib from git "<pinned mathlib repository>" @ "<pinned 40-hex revision>"

lean_lib RsiLean where
  roots := #[`RsiLean.Common]
