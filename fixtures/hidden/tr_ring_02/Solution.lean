-- lean_check: verifier_and_direct (reference proof, hidden from routers; the Lean workflow sends its steps through LeanVerifier and compiles this file directly)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem tr_ring_02 (a b : ℤ) : (a - b) ^ 2 = a ^ 2 - 2 * a * b + b ^ 2 := by
  -- @step:ring_close
  ring

end RsiLean.Fixture
