"""
Tests de aislamiento multiempresa.

Cubren la regresión que motivó `apps.accounts.scoping`: antes, las vistas
resolvían los IDs recibidos por el body con `get_object_or_404(Modelo,
pk=...)` sin filtrar por empresa, así que un usuario autenticado de la
empresa A podía emitir facturas con el punto de venta de la empresa B
(quemándole la numeración del timbrado), mover stock en sus depósitos,
cobrar sus facturas y leer su Kardex.
"""
import datetime
from decimal import Decimal

import pytest
from django.core.exceptions import ImproperlyConfigured

from apps.accounts.scoping import EMPRESA_PATHS, GLOBAL, SELF, empresa_path, scoped_queryset

pytestmark = pytest.mark.django_db


# ----------------------------------------------------------------------
# Segunda empresa completa, ajena a los fixtures del conftest.
# ----------------------------------------------------------------------
@pytest.fixture
def empresa_ajena(db, pyg):
    from apps.companies.models import Empresa

    return Empresa.objects.create(
        razon_social="Competencia SA", nombre_comercial="Competencia", ruc="80099998-7",
        moneda_default=pyg, direccion="Otra calle 999", timbrado_numero="99999999",
    )


@pytest.fixture
def sucursal_ajena(db, empresa_ajena):
    from apps.companies.models import Sucursal

    return Sucursal.objects.create(empresa=empresa_ajena, codigo="001", nombre="Matriz Ajena", es_casa_matriz=True)


@pytest.fixture
def deposito_ajeno(db, sucursal_ajena):
    from apps.companies.models import Deposito

    return Deposito.objects.create(sucursal=sucursal_ajena, codigo="DX", nombre="Deposito Ajeno")


@pytest.fixture
def punto_venta_ajeno(db, sucursal_ajena):
    from apps.companies.models import PuntoVenta

    return PuntoVenta.objects.create(
        sucursal=sucursal_ajena, codigo="PX", nombre="Caja Ajena", establecimiento="002", punto_expedicion="002"
    )


@pytest.fixture
def cliente_ajeno(db, empresa_ajena, pyg):
    from apps.customers.models import Cliente

    return Cliente.objects.create(
        empresa=empresa_ajena, razon_social="Cliente Ajeno SA", ruc="80088888-2", moneda_default=pyg
    )


@pytest.fixture
def producto_ajeno(db, empresa_ajena, pyg, unidad_medida):
    from apps.products.models import Producto

    return Producto.objects.create(
        empresa=empresa_ajena, codigo="PX-001", nombre="Producto Ajeno", unidad_medida=unidad_medida,
        moneda_costo=pyg, moneda_precio=pyg, precio=Decimal("50000"), costo=Decimal("30000"),
    )


# ----------------------------------------------------------------------
# El registro en si
# ----------------------------------------------------------------------
class TestRegistroDeScoping:
    def test_todos_los_lookups_registrados_son_validos(self):
        """Un lookup mal escrito filtraria datos o rompería en producción."""
        from django.apps import apps as django_apps

        for label, path in EMPRESA_PATHS.items():
            model = django_apps.get_model(label)
            if path in (GLOBAL, SELF):
                continue
            for lookup in (path,) if isinstance(path, str) else path:
                model._default_manager.filter(**{lookup: None}).query  # no debe levantar

    def test_modelo_no_registrado_falla_en_vez_de_no_filtrar(self):
        from apps.logistics.models import OrdenPickingItem

        with pytest.raises(ImproperlyConfigured, match="EMPRESA_PATHS"):
            empresa_path(OrdenPickingItem)

    def test_usuario_sin_empresa_no_ve_nada(self, db, producto):
        from apps.accounts.models import User
        from apps.products.models import Producto

        huerfano = User.objects.create_user(
            email="sin@empresa.com", password="Clave123!", first_name="Sin", last_name="Empresa"
        )
        assert scoped_queryset(Producto, huerfano).count() == 0

    def test_superusuario_ve_todas_las_empresas(self, db, producto, producto_ajeno):
        from apps.accounts.models import User
        from apps.products.models import Producto

        admin = User.objects.create_superuser(email="root@erp.com", password="Clave123!")
        assert scoped_queryset(Producto, admin).count() == 2

    def test_catalogos_globales_no_se_filtran(self, db, user, pyg, usd):
        from apps.currencies.models import Currency

        assert scoped_queryset(Currency, user).count() == 2

    def test_la_propia_empresa_se_filtra_por_su_pk(self, db, user, empresa, empresa_ajena):
        from apps.companies.models import Empresa

        assert list(scoped_queryset(Empresa, user)) == [empresa]


# ----------------------------------------------------------------------
# Facturacion: el ataque mas caro (numeracion fiscal ajena)
# ----------------------------------------------------------------------
class TestAislamientoFacturacion:
    def _payload(self, empresa, sucursal, punto_venta, cliente, producto):
        return {
            "empresa": empresa.id, "sucursal": sucursal.id, "punto_venta": punto_venta.id,
            "cliente": cliente.id, "tipo_documento": "FACTURA", "moneda_code": "PYG",
            "condicion_venta": "CONTADO", "afecta_inventario": False,
            "fecha_emision": str(datetime.date.today()),
            "items": [{"producto_id": producto.id, "cantidad": "1", "precio_unitario": "100000"}],
        }

    def test_no_puede_emitir_con_punto_de_venta_de_otra_empresa(
        self, auth_client, empresa, sucursal, cliente, producto, punto_venta_ajeno
    ):
        payload = self._payload(empresa, sucursal, punto_venta_ajeno, cliente, producto)
        resp = auth_client.post("/api/billing/documentos/emitir/", payload, format="json")
        assert resp.status_code == 404

    def test_no_puede_emitir_a_nombre_de_otra_empresa(
        self, auth_client, empresa_ajena, sucursal_ajena, punto_venta_ajeno, cliente_ajeno, producto_ajeno
    ):
        payload = self._payload(empresa_ajena, sucursal_ajena, punto_venta_ajeno, cliente_ajeno, producto_ajeno)
        resp = auth_client.post("/api/billing/documentos/emitir/", payload, format="json")
        assert resp.status_code == 404

    def test_no_puede_facturar_a_un_cliente_de_otra_empresa(
        self, auth_client, empresa, sucursal, punto_venta, producto, cliente_ajeno
    ):
        payload = self._payload(empresa, sucursal, punto_venta, cliente_ajeno, producto)
        resp = auth_client.post("/api/billing/documentos/emitir/", payload, format="json")
        assert resp.status_code == 404

    def test_emision_valida_dentro_de_la_propia_empresa_sigue_funcionando(
        self, auth_client, empresa, sucursal, punto_venta, cliente, producto
    ):
        payload = self._payload(empresa, sucursal, punto_venta, cliente, producto)
        resp = auth_client.post("/api/billing/documentos/emitir/", payload, format="json")
        assert resp.status_code == 201, resp.data


# ----------------------------------------------------------------------
# Inventario
# ----------------------------------------------------------------------
class TestAislamientoInventario:
    def test_no_puede_ingresar_stock_en_deposito_de_otra_empresa(
        self, auth_client, producto, deposito_ajeno
    ):
        resp = auth_client.post("/api/inventory/movimientos/entrada/", {
            "producto": producto.id, "deposito": deposito_ajeno.id, "cantidad": "10",
            "costo_unitario": "1000", "moneda_costo_code": "PYG",
        }, format="json")
        assert resp.status_code == 404

    def test_no_puede_transferir_hacia_deposito_de_otra_empresa(
        self, auth_client, producto, deposito, deposito_ajeno
    ):
        resp = auth_client.post("/api/inventory/movimientos/transferencia/", {
            "producto": producto.id, "deposito_origen": deposito.id,
            "deposito_destino": deposito_ajeno.id, "cantidad": "1",
        }, format="json")
        assert resp.status_code == 404

    def test_no_puede_leer_el_kardex_de_un_producto_ajeno(self, auth_client, producto_ajeno):
        resp = auth_client.get(f"/api/inventory/kardex/?producto={producto_ajeno.id}")
        assert resp.status_code == 404

    def test_lote_debe_pertenecer_al_producto_indicado(
        self, auth_client, empresa, pyg, unidad_medida, producto, deposito
    ):
        from apps.products.models import Lote, Producto

        otro = Producto.objects.create(
            empresa=empresa, codigo="P-002", nombre="Otro", unidad_medida=unidad_medida,
            moneda_costo=pyg, moneda_precio=pyg, controla_lote=True,
        )
        lote_de_otro = Lote.objects.create(producto=otro, numero_lote="L-1")

        resp = auth_client.post("/api/inventory/movimientos/entrada/", {
            "producto": producto.id, "deposito": deposito.id, "cantidad": "5",
            "costo_unitario": "1000", "moneda_costo_code": "PYG", "lote": lote_de_otro.id,
        }, format="json")
        assert resp.status_code == 404


# ----------------------------------------------------------------------
# Tesoreria
# ----------------------------------------------------------------------
class TestAislamientoTesoreria:
    def test_no_puede_abrir_una_caja_de_otra_empresa(
        self, auth_client, empresa_ajena, sucursal_ajena, pyg
    ):
        from apps.treasury.models import Caja

        caja_ajena = Caja.objects.create(
            empresa=empresa_ajena, sucursal=sucursal_ajena, codigo="C1", nombre="Caja Ajena"
        )
        resp = auth_client.post("/api/treasury/cajas/abrir/", {
            "caja_id": caja_ajena.id, "moneda_id": pyg.id, "monto_inicial": "0",
        }, format="json")
        assert resp.status_code == 404
