"""
Regresiones de integridad del motor de inventario y de la numeracion
correlativa de documentos internos.
"""
from decimal import Decimal

import pytest

from apps.companies.models import Secuencia
from apps.inventory.services import (
    InsufficientStockError,
    InventoryError,
    InventoryService,
    ProductoNoDescuentaStockError,
)

pytestmark = pytest.mark.django_db


def _entrada(producto, deposito, user, cantidad="10", costo="1000", lote=None):
    return InventoryService.registrar_entrada(
        producto=producto, deposito=deposito, cantidad=cantidad, costo_unitario=costo,
        moneda_costo_code="PYG", usuario=user, lote=lote,
    )


class TestValidacionDeCantidades:
    def test_entrada_con_cantidad_cero_es_rechazada(self, producto, deposito, user, pyg):
        with pytest.raises(InventoryError, match="mayor a cero"):
            _entrada(producto, deposito, user, cantidad="0")

    def test_entrada_con_cantidad_negativa_es_rechazada(self, producto, deposito, user, pyg):
        with pytest.raises(InventoryError, match="mayor a cero"):
            _entrada(producto, deposito, user, cantidad="-5")

    def test_salida_con_cantidad_negativa_es_rechazada(self, producto, deposito, user, pyg):
        _entrada(producto, deposito, user, cantidad="10")
        with pytest.raises(InventoryError, match="mayor a cero"):
            InventoryService.registrar_salida(
                producto=producto, deposito=deposito, cantidad="-3", usuario=user
            )

    def test_un_float_no_contamina_el_kardex_con_decimales_espurios(self, producto, deposito, user, pyg):
        """Decimal(2.1) produce 2.100000000000000088...; Decimal(str(2.1)) no."""
        movimiento = _entrada(producto, deposito, user, cantidad=2.1)
        assert movimiento.cantidad == Decimal("2.1")


class TestTrazabilidadPorLote:
    def test_lote_de_otro_producto_es_rechazado(self, empresa, producto, deposito, user, pyg, unidad_medida):
        from apps.products.models import Lote, Producto

        otro = Producto.objects.create(
            empresa=empresa, codigo="P-OTRO", nombre="Otro", unidad_medida=unidad_medida,
            moneda_costo=pyg, moneda_precio=pyg, controla_lote=True,
        )
        lote_ajeno = Lote.objects.create(producto=otro, numero_lote="L-1")

        with pytest.raises(InventoryError, match="no pertenece al producto"):
            _entrada(producto, deposito, user, lote=lote_ajeno)

    def test_producto_con_control_de_lote_exige_lote(self, producto, deposito, user, pyg):
        producto.controla_lote = True
        producto.save(update_fields=["controla_lote"])

        with pytest.raises(InventoryError, match="se controla por lote"):
            _entrada(producto, deposito, user)


class TestTransferencias:
    def test_un_servicio_no_se_puede_transferir(self, empresa, deposito, deposito_b, user, pyg, unidad_medida):
        from apps.products.models import Producto

        servicio = Producto.objects.create(
            empresa=empresa, tipo=Producto.TIPO_SERVICIO, codigo="S-1", nombre="Instalación",
            unidad_medida=unidad_medida, moneda_costo=pyg, moneda_precio=pyg,
        )
        with pytest.raises(ProductoNoDescuentaStockError):
            InventoryService.registrar_transferencia(
                producto=servicio, deposito_origen=deposito, deposito_destino=deposito_b,
                cantidad="1", usuario=user,
            )

    def test_transferencia_conserva_el_costo_y_las_cantidades(self, producto, deposito, deposito_b, user, pyg):
        _entrada(producto, deposito, user, cantidad="10", costo="1000")

        salida, entrada = InventoryService.registrar_transferencia(
            producto=producto, deposito_origen=deposito, deposito_destino=deposito_b,
            cantidad="4", usuario=user,
        )

        assert salida.costo_unitario_pyg == entrada.costo_unitario_pyg
        assert producto.saldos.get(deposito=deposito, lote=None).cantidad == Decimal("6")
        assert producto.saldos.get(deposito=deposito_b, lote=None).cantidad == Decimal("4")


class TestDisponibilidadParaVenta:
    def test_las_reservas_descuentan_de_lo_disponible(self, producto, deposito, user, pyg):
        _entrada(producto, deposito, user, cantidad="10")

        InventoryService.reservar_stock(
            producto=producto, deposito=deposito, cantidad="3",
            referencia_tipo="PEDIDO_WEB", referencia_id="1",
        )

        assert InventoryService.cantidad_disponible_venta(producto, deposito) == Decimal("7")

    def test_no_se_puede_reservar_mas_de_lo_disponible(self, producto, deposito, user, pyg):
        _entrada(producto, deposito, user, cantidad="5")

        with pytest.raises(InsufficientStockError):
            InventoryService.reservar_stock(
                producto=producto, deposito=deposito, cantidad="6",
                referencia_tipo="PEDIDO_WEB", referencia_id="1",
            )

    def test_disponibilidad_de_un_producto_con_lotes_suma_todos_los_lotes(
        self, producto, deposito, user, pyg
    ):
        """
        Antes se filtraba `lote=None`, así que un producto con control de
        lote daba disponible 0 aunque tuviera stock, y con reservas activas
        devolvía un número negativo.
        """
        from apps.products.models import Lote

        producto.controla_lote = True
        producto.save(update_fields=["controla_lote"])
        lote_a = Lote.objects.create(producto=producto, numero_lote="A")
        lote_b = Lote.objects.create(producto=producto, numero_lote="B")

        _entrada(producto, deposito, user, cantidad="4", lote=lote_a)
        _entrada(producto, deposito, user, cantidad="6", lote=lote_b)

        assert InventoryService.cantidad_disponible_venta(producto, deposito) == Decimal("10")

    def test_liberar_reservas_devuelve_la_disponibilidad(self, producto, deposito, user, pyg):
        _entrada(producto, deposito, user, cantidad="10")
        InventoryService.reservar_stock(
            producto=producto, deposito=deposito, cantidad="10",
            referencia_tipo="PEDIDO_WEB", referencia_id="7",
        )
        assert InventoryService.cantidad_disponible_venta(producto, deposito) == Decimal("0")

        InventoryService.liberar_reservas_de_referencia("PEDIDO_WEB", "7")

        assert InventoryService.cantidad_disponible_venta(producto, deposito) == Decimal("10")


class TestValorizacion:
    def test_el_total_lo_agrega_la_base_y_coincide_con_la_suma_manual(
        self, empresa, producto, deposito, deposito_b, user, pyg
    ):
        _entrada(producto, deposito, user, cantidad="10", costo="1500")
        _entrada(producto, deposito_b, user, cantidad="4", costo="2000")

        saldos = InventoryService.get_valorizacion(empresa=empresa)
        total = InventoryService.get_valor_total_inventario(saldos)

        assert total == Decimal("23000")
        assert total == sum(s.valor_total_pyg for s in saldos)


class TestNumeracionCorrelativa:
    def test_la_secuencia_es_correlativa_y_por_empresa(self, empresa, pyg):
        from apps.companies.models import Empresa

        otra = Empresa.objects.create(
            razon_social="Otra SA", ruc="80022222-2", moneda_default=pyg,
            direccion="x", timbrado_numero="2222",
        )

        primeros = [Secuencia.siguiente(empresa, Secuencia.CLAVE_ORDEN_COMPRA) for _ in range(3)]
        de_la_otra = Secuencia.siguiente(otra, Secuencia.CLAVE_ORDEN_COMPRA)

        assert primeros == [
            f"OC-{empresa.id:03d}-000001",
            f"OC-{empresa.id:03d}-000002",
            f"OC-{empresa.id:03d}-000003",
        ]
        # La numeración de una empresa no depende de lo que haga la otra.
        assert de_la_otra == f"OC-{otra.id:03d}-000001"

    def test_cada_clave_lleva_su_propio_contador(self, empresa):
        oc = Secuencia.siguiente(empresa, Secuencia.CLAVE_ORDEN_COMPRA)
        rec = Secuencia.siguiente(empresa, Secuencia.CLAVE_RECEPCION)
        ped = Secuencia.siguiente(empresa, Secuencia.CLAVE_PEDIDO_WEB)

        assert oc.endswith("000001")
        assert rec.endswith("000001")
        assert ped.endswith("000001")
        assert oc.startswith("OC-") and rec.startswith("REC-") and ped.startswith("PED-")

    def test_numeros_de_orden_de_compra_no_se_repiten(self, empresa, sucursal, proveedor, user, pyg):
        from apps.purchases.models import OrdenCompra
        from apps.purchases.services import PurchaseService

        numeros = set()
        for _ in range(5):
            numero = PurchaseService.generar_numero_orden_compra(empresa)
            OrdenCompra.objects.create(
                empresa=empresa, sucursal=sucursal, proveedor=proveedor,
                numero=numero, moneda=pyg, usuario=user,
            )
            numeros.add(numero)

        assert len(numeros) == 5
