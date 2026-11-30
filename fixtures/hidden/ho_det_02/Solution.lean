-- lean_check: verifier_and_direct (reference proof, hidden from routers; the Lean workflow sends its steps through LeanVerifier and compiles this file directly)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem ho_det_02 (k a b c d : ℤ) : (k * a) * (k * d) - (k * b) * (k * c) = k ^ 2 * (a * d - b * c) := by
  -- @step:ring_close
  ring

end RsiLean.Fixture
