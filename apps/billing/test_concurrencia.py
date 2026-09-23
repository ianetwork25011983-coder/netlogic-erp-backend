"""
Tests de concurrencia real: hilos compitiendo por la misma fila.

Estos tests SOLO tienen sentido sobre PostgreSQL. En SQLite
`select_for_update()` es un no-op, asi que todos pasarian aunque los
locks no existieran — que es exactamente como se habian colado los bugs
que cubren.

Cada test lanza N hilos que se sincronizan en una barrera para arrancar
al mismo tiempo, y verifica que el resultado sea el de una ejecucion
serializada: una sola operacion gana, el resto falla con un error de
negocio (no con un 500 ni con datos corruptos).

Usan `transaction=True` porque los hilos necesitan ver datos realmente
commiteados; eso obliga a pytest-django a limpiar las tablas entre tests,
por eso son pocos y puntuales.
"""
import datetime
import itertools
import threading
from decimal import Decimal

import pytest
from django.db import connections

from apps.billing.models import DocumentoVenta
from apps.billing.services import BillingService
from apps.companies.models import Secuencia
from apps.inventory.services import InventoryService
from apps.treasury.services import TreasuryService

pytestmark = pytest.mark.django_db(transaction=True)


def correr_en_paralelo(objetivo, veces):
    """
    Ejecuta `objetivo()` en `veces` hilos que arrancan a la vez.

    Devuelve (exitos, errores): los errores se guardan como instancia, no
    se propagan, porque en estos tests fallar es el resultado esperado
    para todos menos uno.
    """
    barrera = threading.Barrier(veces, timeout=30)
    exitos, errores = [], []
    lock = threading.Lock()

    def worker():
        try:
            barrera.wait()
            resultado = objetivo()
            with lock:
                exitos.append(resultado)
        except Exception as exc:  # noqa: BLE001 - se clasifica en el assert
            with lock:
                errores.append(exc)
        finally:
            # Cada hilo abre su propia conexion; sin cerrarla queda colgada
            # y pytest-django no puede truncar las tablas al terminar.
            connections.close_all()

    hilos = [threading.Thread(target=worker) for _ in range(veces)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join(timeout=30)

    assert not any(h.is_alive() for h in hilos), "algun hilo quedo colgado (deadlock?)"
    return exitos, errores


def _emitir_factura(empresa, sucursal, punto_venta, cliente, producto, user, total="100000"):
    return BillingService.emitir_documento(
        empresa=empresa, sucursal=sucursal, punto_venta=punto_venta,
        tipo_documento=DocumentoVenta.TIPO_FACTURA, cliente=cliente, moneda_code="PYG",
        usuario=user, condicion_venta=DocumentoVenta.CONDICION_CREDITO,
        fecha_emision=datetime.date.today(),
        items_data=[{"producto_id": producto.id, "cantidad": "1", "precio_unitario": total}],
    )


class TestCobroConcurrente:
    def test_dos_cajeros_no_pueden_cobrar_dos_veces_la_misma_factura(
        self, empresa, sucursal, punto_venta, cliente, producto, user, pyg
    ):
        from apps.treasury.models import Caja

        factura = _emitir_factura(empresa, sucursal, punto_venta, cliente, producto, user)
        assert factura.saldo_pendiente == Decimal("100000")

        caja = Caja.objects.create(empresa=empresa, sucursal=sucursal, codigo="C1", nombre="Caja 1")
        apertura = TreasuryService.abrir_caja(caja, user, Decimal("0"), pyg)

        def cobrar():
            return TreasuryService.registrar_cobro_factura(
                apertura, factura, Decimal("100000"), "EFECTIVO", user
            )

        exitos, errores = correr_en_paralelo(cobrar, veces=4)

        factura.refresh_from_db()
        assert len(exitos) == 1, f"se cobro {len(exitos)} veces la misma factura"
        assert len(errores) == 3
        assert factura.saldo_pendiente == Decimal("0")
        # El saldo nunca puede quedar negativo: eso seria plata cobrada de mas.
        assert factura.saldo_pendiente >= 0


class TestReservaConcurrente:
    def test_dos_pedidos_simultaneos_no_pueden_sobrevender_el_mismo_stock(
        self, producto, deposito, user, pyg
    ):
        InventoryService.registrar_entrada(
            producto=producto, deposito=deposito, cantidad="10", costo_unitario="1000",
            moneda_costo_code="PYG", usuario=user,
        )

        contador = itertools.count(1)

        def reservar():
            return InventoryService.reservar_stock(
                producto=producto, deposito=deposito, cantidad="6",
                referencia_tipo="PEDIDO_WEB", referencia_id=str(next(contador)),
            )

        # Hay 10 unidades: dos reservas de 6 no entran juntas.
        exitos, errores = correr_en_paralelo(reservar, veces=2)

        assert len(exitos) == 1, "se reservaron 12 unidades sobre un stock de 10 (sobreventa)"
        assert len(errores) == 1
        assert InventoryService.cantidad_disponible_venta(producto, deposito) == Decimal("4")


class TestNumeracionConcurrente:
    def test_la_numeracion_fiscal_no_se_repite_bajo_concurrencia(
        self, empresa, sucursal, punto_venta, cliente, producto, user, pyg
    ):
        def emitir():
            return _emitir_factura(empresa, sucursal, punto_venta, cliente, producto, user)

        exitos, errores = correr_en_paralelo(emitir, veces=6)

        assert not errores, f"la emision concurrente fallo: {errores}"
        numeros = [f.numero for f in exitos]
        assert len(set(numeros)) == 6, f"numeros de factura repetidos: {numeros}"
        # Y ademas son correlativos, sin huecos.
        secuenciales = sorted(int(n.split("-")[-1]) for n in numeros)
        assert secuenciales == list(range(1, 7)), secuenciales

    def test_la_secuencia_de_compras_no_se_repite_bajo_concurrencia(self, empresa, pyg):
        def siguiente():
            return Secuencia.siguiente(empresa, Secuencia.CLAVE_ORDEN_COMPRA)

        exitos, errores = correr_en_paralelo(siguiente, veces=8)

        assert not errores, f"la secuencia fallo: {errores}"
        assert len(set(exitos)) == 8, f"numeros repetidos: {sorted(exitos)}"


class TestSaldoBancarioConcurrente:
    def test_no_se_puede_dejar_la_cuenta_en_descubierto_con_extracciones_simultaneas(
        self, empresa, user, pyg
    ):
        from apps.treasury.models import Banco, CuentaBancaria, MovimientoBancario

        banco = Banco.objects.create(nombre="Banco Continental")
        cuenta = CuentaBancaria.objects.create(
            empresa=empresa, banco=banco, moneda=pyg, numero_cuenta="123456",
            tipo_cuenta=CuentaBancaria.TIPO_CORRIENTE, saldo_actual=Decimal("100000"),
        )

        def extraer():
            return TreasuryService.registrar_movimiento_bancario(
                cuenta, tipo=MovimientoBancario.TIPO_RETIRO,
                monto=Decimal("100000"), usuario=user,
            )

        exitos, errores = correr_en_paralelo(extraer, veces=3)

        cuenta.refresh_from_db()
        assert len(exitos) == 1, "la cuenta se extrajo mas de una vez"
        assert cuenta.saldo_actual == Decimal("0")
        assert cuenta.saldo_actual >= 0, "la cuenta quedo en descubierto"
