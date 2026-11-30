-- lean_check: verifier_and_direct (reference proof, hidden from routers; the Lean workflow sends its steps through LeanVerifier and compiles this file directly)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem ho_det_01 (a b c d e f g h : ℤ) :
    (a * d - b * c) * (e * h - f * g) =
      (a * e + b * g) * (c * f + d * h) - (a * f + b * h) * (c * e + d * g) := by
  -- @step:ring_close
  ring

end RsiLean.Fixture
