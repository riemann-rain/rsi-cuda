-- lean_check: verifier_and_direct (reference proof, hidden from routers; the Lean workflow sends its steps through LeanVerifier and compiles this file directly)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem diag_frob_consec_02 : ∀ x : ZMod 24, x * (x + 1) * (x + 2) * (x + 3) = 0 := by
  -- @step:decide_close
  decide

end RsiLean.Fixture
