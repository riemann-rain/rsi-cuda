-- lean_check: verifier_and_direct (reference proof, hidden from routers; the Lean workflow sends its steps through LeanVerifier and compiles this file directly)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem diag_sq_cube_02 : ∀ x : ZMod 7, x ^ 3 = 0 ∨ x ^ 3 = 1 ∨ x ^ 3 = -1 := by
  -- @step:decide_close
  decide

end RsiLean.Fixture
