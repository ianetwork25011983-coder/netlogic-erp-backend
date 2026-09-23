"""
Regresiones del ciclo factura -> nota de credito/debito -> cobro.

Antes, una Nota de Credito no tocaba `DocumentoVenta.saldo_pendiente`
de la factura que afectaba: Tesoreria seguia exigiendo el cobro del monto
completo y la cuenta corriente del cliente quedaba inflada. Tampoco habia
control sobre anular una factura ya cobrada, ni sobre convertir dos veces
el mismo presupuesto.
"""
import datetime
from decimal import Decimal

import pytest

from apps.billing.models import DocumentoVenta
from apps.billing.services import BillingError, BillingService
from apps.inventory.services import InventoryService
from apps.treasury.services import TreasuryError, TreasuryService

pytestmark = pytest.mark.django_db


def _emitir(tipo, *, empresa, sucursal, punto_venta, cliente, producto, user,
            total_unitario="100000", cantidad="1", referencia=None, condicion="CREDITO"):
    return BillingService.emitir_documento(
        empresa=empresa, sucursal=sucursal, punto_venta=punto_venta, tipo_documento=tipo,
        cliente=cliente, moneda_code="PYG", usuario=user, condicion_venta=condicion,
        documento_referencia=referencia,
        items_data=[{"producto_id": producto.id, "cantidad": cantidad, "precio_unitario": total_unitario}],
    )


@pytest.fixture
def caja_abierta(db, empresa, sucursal, user, pyg):
    from apps.treasury.models import Caja

    caja = Caja.objects.create(empresa=empresa, sucursal=sucursal, codigo="C1", nombre="Caja Principal")
    return TreasuryService.abrir_caja(caja, user, Decimal("0"), pyg)


class TestNotaCreditoAfectaSaldo:
    def test_nota_credito_reduce_el_saldo_pendiente_de_la_factura(
        self, empresa, sucursal, punto_venta, cliente, producto, user
    ):
        factura = _emitir("FACTURA", empresa=empresa, sucursal=sucursal, punto_venta=punto_venta,
                          cliente=cliente, producto=producto, user=user, total_unitario="100000")
        assert factura.saldo_pendiente == Decimal("100000")

        _emitir("NOTA_CREDITO", empresa=empresa, sucursal=sucursal, punto_venta=punto_venta,
                cliente=cliente, producto=producto, user=user, total_unitario="30000", referencia=factura)

        factura.refresh_from_db()
        assert factura.saldo_pendiente == Decimal("70000")

    def test_nota_debito_aumenta_el_saldo_pendiente(
        self, empresa, sucursal, punto_venta, cliente, producto, user
    ):
        factura = _emitir("FACTURA", empresa=empresa, sucursal=sucursal, punto_venta=punto_venta,
                          cliente=cliente, producto=producto, user=user, total_unitario="100000")

        _emitir("NOTA_DEBITO", empresa=empresa, sucursal=sucursal, punto_venta=punto_venta,
                cliente=cliente, producto=producto, user=user, total_unitario="5000", referencia=factura)

        factura.refresh_from_db()
        assert factura.saldo_pendiente == Decimal("105000")

    def test_notas_de_credito_no_pueden_superar_el_total_de_la_factura(
        self, empresa, sucursal, punto_venta, cliente, producto, user
    ):
        factura = _emitir("FACTURA", empresa=empresa, sucursal=sucursal, punto_venta=punto_venta,
                          cliente=cliente, producto=producto, user=user, total_unitario="100000")

        with pytest.raises(BillingError, match="superar"):
            _emitir("NOTA_CREDITO", empresa=empresa, sucursal=sucursal, punto_venta=punto_venta,
                    cliente=cliente, producto=producto, user=user, total_unitario="150000", referencia=factura)

    def test_anular_la_nota_de_credito_devuelve_el_saldo_a_la_factura(
        self, empresa, sucursal, punto_venta, cliente, producto, user
    ):
        factura = _emitir("FACTURA", empresa=empresa, sucursal=sucursal, punto_venta=punto_venta,
                          cliente=cliente, producto=producto, user=user, total_unitario="100000")
        nota = _emitir("NOTA_CREDITO", empresa=empresa, sucursal=sucursal, punto_venta=punto_venta,
                       cliente=cliente, producto=producto, user=user, total_unitario="30000", referencia=factura)

        BillingService.anular_documento(nota, "Error de carga", user)

        factura.refresh_from_db()
        assert factura.saldo_pendiente == Decimal("100000")


class TestReglasDeAnulacion:
    def test_no_se_puede_anular_una_factura_ya_cobrada(
        self, empresa, sucursal, punto_venta, cliente, producto, user, caja_abierta
    ):
        factura = _emitir("FACTURA", empresa=empresa, sucursal=sucursal, punto_venta=punto_venta,
                          cliente=cliente, producto=producto, user=user, total_unitario="100000")
        TreasuryService.registrar_cobro_factura(caja_abierta, factura, Decimal("50000"), "EFECTIVO", user)

        with pytest.raises(BillingError, match="cobros registrados"):
            BillingService.anular_documento(factura, "Me equivoque", user)

    def test_no_se_puede_anular_una_factura_con_notas_vigentes(
        self, empresa, sucursal, punto_venta, cliente, producto, user
    ):
        factura = _emitir("FACTURA", empresa=empresa, sucursal=sucursal, punto_venta=punto_venta,
                          cliente=cliente, producto=producto, user=user, total_unitario="100000")
        _emitir("NOTA_CREDITO", empresa=empresa, sucursal=sucursal, punto_venta=punto_venta,
                cliente=cliente, producto=producto, user=user, total_unitario="10000", referencia=factura)

        with pytest.raises(BillingError, match="notas asociadas"):
            BillingService.anular_documento(factura, "Me equivoque", user)


class TestCobros:
    def test_no_se_puede_cobrar_dos_veces_el_saldo_completo(
        self, empresa, sucursal, punto_venta, cliente, producto, user, caja_abierta
    ):
        factura = _emitir("FACTURA", empresa=empresa, sucursal=sucursal, punto_venta=punto_venta,
                          cliente=cliente, producto=producto, user=user, total_unitario="100000")

        TreasuryService.registrar_cobro_factura(caja_abierta, factura, Decimal("100000"), "EFECTIVO", user)

        # La instancia en memoria todavia dice saldo 100000; el servicio debe
        # releer el saldo real de la base antes de validar.
        with pytest.raises(TreasuryError):
            TreasuryService.registrar_cobro_factura(caja_abierta, factura, Decimal("100000"), "EFECTIVO", user)

        factura.refresh_from_db()
        assert factura.saldo_pendiente == Decimal("0")

    def test_no_se_puede_cobrar_una_factura_anulada(
        self, empresa, sucursal, punto_venta, cliente, producto, user, caja_abierta
    ):
        factura = _emitir("FACTURA", empresa=empresa, sucursal=sucursal, punto_venta=punto_venta,
                          cliente=cliente, producto=producto, user=user, total_unitario="100000")
        BillingService.anular_documento(factura, "Duplicada", user)

        with pytest.raises(TreasuryError, match="anulada"):
            TreasuryService.registrar_cobro_factura(caja_abierta, factura, Decimal("1000"), "EFECTIVO", user)

    def test_no_se_puede_cobrar_un_presupuesto(
        self, empresa, sucursal, punto_venta, cliente, producto, user, caja_abierta
    ):
        presupuesto = _emitir("PRESUPUESTO", empresa=empresa, sucursal=sucursal, punto_venta=punto_venta,
                              cliente=cliente, producto=producto, user=user, condicion="CONTADO")
        presupuesto.saldo_pendiente = Decimal("100000")
        presupuesto.save(update_fields=["saldo_pendiente"])

        with pytest.raises(TreasuryError, match="Solo se cobran facturas"):
            TreasuryService.registrar_cobro_factura(caja_abierta, presupuesto, Decimal("1000"), "EFECTIVO", user)

    def test_monto_negativo_es_rechazado(
        self, empresa, sucursal, punto_venta, cliente, producto, user, caja_abierta
    ):
        factura = _emitir("FACTURA", empresa=empresa, sucursal=sucursal, punto_venta=punto_venta,
                          cliente=cliente, producto=producto, user=user)

        with pytest.raises(TreasuryError, match="mayor a cero"):
            TreasuryService.registrar_cobro_factura(caja_abierta, factura, Decimal("-1000"), "EFECTIVO", user)


class TestConversionPresupuesto:
    def test_no_se_puede_facturar_dos_veces_el_mismo_presupuesto(
        self, empresa, sucursal, punto_venta, cliente, producto, user
    ):
        presupuesto = _emitir("PRESUPUESTO", empresa=empresa, sucursal=sucursal, punto_venta=punto_venta,
                              cliente=cliente, producto=producto, user=user, condicion="CONTADO")

        BillingService.convertir_presupuesto_a_factura(
            presupuesto, punto_venta=punto_venta, usuario=user, afecta_inventario=False
        )

        with pytest.raises(BillingError, match="ya fue facturado"):
            BillingService.convertir_presupuesto_a_factura(
                presupuesto, punto_venta=punto_venta, usuario=user, afecta_inventario=False
            )


class TestValidacionesDeLinea:
    def test_documento_sin_lineas_es_rechazado(
        self, empresa, sucursal, punto_venta, cliente, user
    ):
        with pytest.raises(BillingError, match="al menos una línea"):
            BillingService.emitir_documento(
                empresa=empresa, sucursal=sucursal, punto_venta=punto_venta,
                tipo_documento="FACTURA", cliente=cliente, moneda_code="PYG",
                items_data=[], usuario=user,
            )

    def test_cantidad_cero_es_rechazada(
        self, empresa, sucursal, punto_venta, cliente, producto, user
    ):
        with pytest.raises(BillingError, match="mayor a cero"):
            _emitir("FACTURA", empresa=empresa, sucursal=sucursal, punto_venta=punto_venta,
                    cliente=cliente, producto=producto, user=user, cantidad="0")

    def test_descuento_fuera_de_rango_es_rechazado(
        self, empresa, sucursal, punto_venta, cliente, producto, user
    ):
        with pytest.raises(BillingError, match="entre 0 y 100"):
            BillingService.emitir_documento(
                empresa=empresa, sucursal=sucursal, punto_venta=punto_venta,
                tipo_documento="FACTURA", cliente=cliente, moneda_code="PYG", usuario=user,
                items_data=[{
                    "producto_id": producto.id, "cantidad": "1",
                    "precio_unitario": "100000", "descuento_porcentaje": "150",
                }],
            )

    def test_no_se_puede_facturar_un_producto_de_otra_empresa(
        self, empresa, sucursal, punto_venta, cliente, user, pyg, unidad_medida
    ):
        from apps.companies.models import Empresa
        from apps.products.models import Producto

        otra = Empresa.objects.create(
            razon_social="Otra SA", ruc="80011111-1", moneda_default=pyg,
            direccion="x", timbrado_numero="1111",
        )
        ajeno = Producto.objects.create(
            empresa=otra, codigo="AJ-1", nombre="Ajeno", unidad_medida=unidad_medida,
            moneda_costo=pyg, moneda_precio=pyg,
        )

        with pytest.raises(BillingError, match="otra empresa"):
            _emitir("FACTURA", empresa=empresa, sucursal=sucursal, punto_venta=punto_venta,
                    cliente=cliente, producto=ajeno, user=user)


class TestRedondeoPorMoneda:
    def test_factura_en_guaranies_no_queda_con_decimales(
        self, empresa, sucursal, punto_venta, cliente, producto, user, impuesto_iva10
    ):
        """El guarani no tiene decimales: 33333 * 10% = 3333.3 debe redondear a 3333."""
        producto.impuesto = impuesto_iva10
        producto.save(update_fields=["impuesto"])

        factura = _emitir("FACTURA", empresa=empresa, sucursal=sucursal, punto_venta=punto_venta,
                          cliente=cliente, producto=producto, user=user, total_unitario="33333")

        assert factura.impuesto_total == factura.impuesto_total.to_integral_value()
        assert factura.total == factura.total.to_integral_value()
        assert factura.impuesto_total == Decimal("3333")
