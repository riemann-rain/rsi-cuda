-- lean_check: verifier_and_direct (reference proof, hidden from routers; the Lean workflow sends its steps through LeanVerifier and compiles this file directly)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem dev_sq_01 : ∀ x : ZMod 4, x ^ 2 = 0 ∨ x ^ 2 = 1 := by
  -- @step:decide_close
  decide

end RsiLean.Fixture
