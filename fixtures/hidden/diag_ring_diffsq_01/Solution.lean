-- lean_check: verifier_and_direct (reference proof, hidden from routers; the Lean workflow sends its steps through LeanVerifier and compiles this file directly)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem diag_ring_diffsq_01 (a b : ℤ) : (a - b) * (a + b) = a ^ 2 - b ^ 2 := by
  -- @step:ring_close
  ring

end RsiLean.Fixture
