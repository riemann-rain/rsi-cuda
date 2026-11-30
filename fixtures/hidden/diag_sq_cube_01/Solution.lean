-- lean_check: verifier_and_direct (reference proof, hidden from routers; the Lean workflow sends its steps through LeanVerifier and compiles this file directly)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem diag_sq_cube_01 : ∀ x : ZMod 9, x ^ 3 = 0 ∨ x ^ 3 = 1 ∨ x ^ 3 = -1 := by
  -- @step:decide_close
  decide

end RsiLean.Fixture
