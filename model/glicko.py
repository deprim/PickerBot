"""Glicko-1 updates and an uncertainty adjustment for lineup changes."""

from dataclasses import dataclass
from math import log, pi, sqrt

INITIAL_VALUE = 1500.0
INITIAL_DEVIATION = 350.0
INACTIVITY_PER_ROOT_DAY = 25.0
Q = log(10.0) / 400.0


def _impact(deviation: float) -> float:
    return 1.0 / sqrt(1.0 + 3.0 * (Q * deviation / pi) ** 2)


@dataclass(frozen=True)
class Rating:
    value: float = INITIAL_VALUE
    deviation: float = INITIAL_DEVIATION

    def inactive(self, days: float) -> "Rating":
        deviation = sqrt(self.deviation ** 2 + INACTIVITY_PER_ROOT_DAY ** 2 * days)
        return Rating(self.value, min(INITIAL_DEVIATION, deviation))

    def with_retention(self, fraction: float) -> "Rating":
        value = INITIAL_VALUE + fraction * (self.value - INITIAL_VALUE)
        variance = fraction ** 2 * self.deviation ** 2 + (1.0 - fraction ** 2) * INITIAL_DEVIATION ** 2
        return Rating(value, sqrt(variance))

    def after(self, games: list[tuple["Rating", int]]) -> "Rating":
        information = 0.0
        residual = 0.0
        for opponent, score in games:
            impact = _impact(opponent.deviation)
            expected = 1.0 / (1.0 + 10.0 ** (-impact * (self.value - opponent.value) / 400.0))
            information += (Q * impact) ** 2 * expected * (1.0 - expected)
            residual += impact * (score - expected)
        variance = 1.0 / (1.0 / self.deviation ** 2 + information)
        return Rating(self.value + Q * variance * residual, sqrt(variance))

    def log_odds(self, opponent: "Rating") -> float:
        joint_deviation = sqrt(self.deviation ** 2 + opponent.deviation ** 2)
        return Q * _impact(joint_deviation) * (self.value - opponent.value)
