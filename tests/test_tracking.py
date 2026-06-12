"""Tests del seguimiento persistente (SQLite) de ``pjn_mcp.tracking.Tracker``.

Cubren el ABM de claves seguidas y la detección de novedades a partir de
snapshots de la fecha "Últ. Act.". Se usa ``Tracker(":memory:")`` para una base
efímera por test. Los Expedientes se construyen a mano (datos sintéticos) para no
depender de los fixtures HTML.
"""

from __future__ import annotations

import pytest

from pjn_mcp.models import Expediente, Novedad
from pjn_mcp.tracking import Tracker


def _exp(numero: str, fecha: str, situacion: str = "EN LETRA", row_index: int = 0) -> Expediente:
    """Construye un Expediente sintético con la fecha "Últ. Act." dada."""
    return Expediente(
        numero=numero,
        dependencia="DEPENDENCIA DE PRUEBA",
        caratula="CARATULA DE PRUEBA",
        situacion=situacion,
        ultima_actuacion=fecha,
        row_index=row_index,
    )


@pytest.fixture
def tracker() -> Tracker:
    """Tracker respaldado por una base SQLite en memoria (efímera por test)."""
    return Tracker(":memory:")


# --------------------------------------------------------------------------- #
# ABM de seguimiento
# --------------------------------------------------------------------------- #
def test_seguir_y_consultar(tracker: Tracker) -> None:
    """Tras seguir una clave, aparece en seguidos y esta_siguiendo es True."""
    exp = _exp("CNE 1/2020", "01/01/2026")
    clave = exp.clave

    assert tracker.esta_siguiendo(clave) is False
    tracker.seguir(exp)
    assert tracker.esta_siguiendo(clave) is True
    assert clave in tracker.seguidos()


def test_seguir_idempotente(tracker: Tracker) -> None:
    """Seguir dos veces la misma clave no la duplica."""
    exp = _exp("CNE 1/2020", "01/01/2026")
    tracker.seguir(exp)
    tracker.seguir(exp)
    assert tracker.seguidos().count(exp.clave) == 1


def test_dejar_de_seguir(tracker: Tracker) -> None:
    """Dejar de seguir quita la clave del conjunto seguido."""
    exp = _exp("CNE 1/2020", "01/01/2026")
    clave = exp.clave
    tracker.seguir(exp)
    tracker.dejar_de_seguir(clave)
    assert tracker.esta_siguiendo(clave) is False
    assert clave not in tracker.seguidos()


# --------------------------------------------------------------------------- #
# Snapshot + detección de novedades
# --------------------------------------------------------------------------- #
def test_primera_vez_genera_novedad_con_fecha_anterior_none(tracker: Tracker) -> None:
    """La primera observación de una clave seguida genera 1 novedad sin fecha previa."""
    exp = _exp("CNE 1/2020", "01/01/2026")
    tracker.seguir(exp)

    novedades = tracker.detectar_novedades([exp], solo_seguidos=True)

    assert len(novedades) == 1
    novedad = novedades[0]
    assert isinstance(novedad, Novedad)
    assert novedad.clave == exp.clave
    assert novedad.fecha_anterior is None
    assert novedad.fecha_nueva == "01/01/2026"


def test_sin_cambio_de_fecha_no_genera_novedad(tracker: Tracker) -> None:
    """Si tras el snapshot la fecha no cambió, no hay novedades."""
    exp = _exp("CNE 1/2020", "01/01/2026")
    tracker.seguir(exp)

    # Primer pase: detecta la novedad inicial y luego persiste el snapshot.
    tracker.detectar_novedades([exp], solo_seguidos=True)
    tracker.snapshot([exp])

    # Segundo pase con la MISMA fecha: sin novedades.
    novedades = tracker.detectar_novedades([exp], solo_seguidos=True)
    assert novedades == []


def test_cambio_de_fecha_genera_novedad_con_fechas_correctas(tracker: Tracker) -> None:
    """Si cambia la fecha, hay 1 novedad con fecha_anterior y fecha_nueva correctas."""
    viejo = _exp("CNE 1/2020", "01/01/2026")
    tracker.seguir(viejo)
    tracker.detectar_novedades([viejo], solo_seguidos=True)
    tracker.snapshot([viejo])  # persiste la fecha vieja como estado base

    nuevo = _exp("CNE 1/2020", "15/03/2026")
    novedades = tracker.detectar_novedades([nuevo], solo_seguidos=True)

    assert len(novedades) == 1
    novedad = novedades[0]
    assert novedad.clave == nuevo.clave
    assert novedad.fecha_anterior == "01/01/2026"
    assert novedad.fecha_nueva == "15/03/2026"


def test_no_seguido_no_genera_novedad_con_solo_seguidos(tracker: Tracker) -> None:
    """Un expediente NO seguido no genera novedad cuando solo_seguidos=True."""
    no_seguido = _exp("CNE 99/2020", "01/01/2026")
    # No se llama a tracker.seguir(...).
    novedades = tracker.detectar_novedades([no_seguido], solo_seguidos=True)
    assert novedades == []
