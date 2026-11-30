-- lean_check: none (challenge statement with a hole for the proof; the Lean workflow compiles the statement with the task's reference proof, never this file)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem ho_det_01 (a b c d e f g h : ℤ) :
    (a * d - b * c) * (e * h - f * g) =
      (a * e + b * g) * (c * f + d * h) - (a * f + b * h) * (c * e + d * g) := by
  sorry

end RsiLean.Fixture
