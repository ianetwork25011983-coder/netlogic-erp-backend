"""
Resolución de objetos con aislamiento multiempresa.

Toda vista que reciba un ID por el body o el query string y lo convierta
en instancia DEBE usar `get_scoped_object` / `scoped_queryset`, nunca
`get_object_or_404(Modelo, pk=...)` directo: sin filtrar por empresa, un
usuario autenticado de la empresa A puede emitir facturas con el punto de
venta de la empresa B (quemándole la numeración fiscal del timbrado),
descontar stock de sus depósitos, cobrar sus facturas o leer su Kardex.

El registro `EMPRESA_PATHS` es explícito a propósito: mapea cada modelo
al lookup del ORM que lo enlaza con su `Empresa`. Un modelo que no esté
registrado hace fallar la llamada (`ImproperlyConfigured`) en lugar de
devolver datos sin filtrar — preferimos romper en desarrollo antes que
filtrar datos de otro tenant en producción.

El valor de cada entrada es uno de:
  - un lookup (`"empresa"`, `"sucursal__empresa"`, ...);
  - una tupla de lookups, cuando el modelo llega a la empresa por más de
    un camino excluyente (ej. `Contacto`, que cuelga de un Cliente *o* de
    un Prospecto); se aplican como OR;
  - `GLOBAL`, para catálogos compartidos entre todas las empresas;
  - `SELF`, para la propia `Empresa` (se filtra por su pk).
"""
from django.apps import apps as django_apps
from django.core.exceptions import ImproperlyConfigured
from django.db.models import Q
from django.shortcuts import get_object_or_404

#: Catálogos compartidos por todas las empresas (monedas, impuestos,
#: unidades de medida, bancos): no se filtran por tenant.
GLOBAL = "__global__"

#: El modelo ES la Empresa: se filtra por su propia pk.
SELF = "__self__"

EMPRESA_PATHS = {
    # --- Catálogos globales ---
    "currencies.Currency": GLOBAL,
    "currencies.ExchangeRate": GLOBAL,
    "products.UnidadMedida": GLOBAL,
    "products.Impuesto": GLOBAL,
    "treasury.Banco": GLOBAL,
    # --- Estructura societaria ---
    "accounts.User": "empresa",
    "companies.Empresa": SELF,
    "companies.Sucursal": "empresa",
    "companies.Secuencia": "empresa",
    "companies.Deposito": "sucursal__empresa",
    "companies.PuntoVenta": "sucursal__empresa",
    # --- Maestros ---
    "products.Producto": "empresa",
    "products.Marca": "empresa",
    "products.Categoria": "empresa",
    "products.Lote": "producto__empresa",
    "products.Serie": "producto__empresa",
    "suppliers.Proveedor": "empresa",
    "customers.Cliente": "empresa",
    # --- Inventario ---
    "inventory.Ubicacion": "deposito__sucursal__empresa",
    "inventory.StockBalance": "producto__empresa",
    "inventory.MovimientoInventario": "producto__empresa",
    "inventory.CapaCosto": "producto__empresa",
    "inventory.StockReserva": "producto__empresa",
    # --- Compras ---
    "purchases.SolicitudCompra": "empresa",
    "purchases.Cotizacion": "empresa",
    "purchases.OrdenCompra": "empresa",
    "purchases.OrdenCompraItem": "orden_compra__empresa",
    "purchases.RecepcionCompra": "orden_compra__empresa",
    "purchases.FacturaProveedor": "empresa",
    # --- Facturación ---
    "billing.DocumentoVenta": "empresa",
    "billing.DocumentoVentaItem": "documento__empresa",
    "billing.SecuenciaDocumento": "punto_venta__sucursal__empresa",
    # --- Precios / CRM / Pedidos ---
    "pricing.ListaPrecio": "empresa",
    "pricing.PrecioProducto": "lista_precio__empresa",
    "pricing.Promocion": "empresa",
    "pricing.Cupon": "empresa",
    "crm.Prospecto": "empresa",
    "crm.Contacto": ("cliente__empresa", "prospecto__empresa"),
    "crm.Interaccion": ("prospecto__empresa", "oportunidad__empresa"),
    "crm.EtapaPipeline": "empresa",
    "crm.Oportunidad": "empresa",
    "orders.PedidoWeb": "empresa",
    "customer_portal.PortalUser": "cliente__empresa",
    # --- Tesorería ---
    "treasury.Caja": "empresa",
    "treasury.AperturaCaja": "caja__empresa",
    "treasury.MovimientoCaja": "apertura_caja__caja__empresa",
    "treasury.CierreCaja": "apertura_caja__caja__empresa",
    "treasury.CuentaBancaria": "empresa",
    "treasury.MovimientoBancario": "cuenta_bancaria__empresa",
    # --- Logística ---
    "logistics.Transportista": "empresa",
    "logistics.Vehiculo": "transportista__empresa",
    "logistics.Ruta": "empresa",
    "logistics.OrdenPicking": "pedido_web__empresa",
    "logistics.OrdenPacking": "orden_picking__pedido_web__empresa",
    "logistics.Despacho": "empresa",
    "logistics.DespachoDocumento": "despacho__empresa",
    # --- Automatización ---
    "automation.ReglaAutomatizacion": "empresa",
    "automation.Alerta": "empresa",
    "automation.EjecucionRegla": "regla__empresa",
}


def _label(model):
    return f"{model._meta.app_label}.{model.__name__}"


def empresa_path(model) -> str:
    """Lookup del ORM que enlaza `model` con su Empresa, o `GLOBAL`."""
    try:
        return EMPRESA_PATHS[_label(model)]
    except KeyError:
        raise ImproperlyConfigured(
            f"{_label(model)} no está registrado en apps.accounts.scoping.EMPRESA_PATHS. "
            f"Agregá el lookup hacia su Empresa (o GLOBAL si es un catálogo compartido) "
            f"antes de resolverlo desde una vista."
        ) from None


def scoped_queryset(model, user, queryset=None):
    """
    Queryset de `model` restringido a la empresa de `user`.

    Un superusuario ve todo. Un usuario sin empresa asignada que no sea
    superusuario no ve nada (fail closed).
    """
    qs = model._default_manager.all() if queryset is None else queryset

    if getattr(user, "is_superuser", False):
        return qs

    path = empresa_path(model)
    if path == GLOBAL:
        return qs

    empresa = getattr(user, "empresa", None)
    if empresa is None:
        return qs.none()

    if path == SELF:
        return qs.filter(pk=empresa.pk)

    if isinstance(path, (tuple, list)):
        condicion = Q()
        for lookup in path:
            condicion |= Q(**{lookup: empresa})
        return qs.filter(condicion).distinct()

    return qs.filter(**{path: empresa})


def get_scoped_object(model, user, pk, *, queryset=None, **extra_filters):
    """
    Equivalente a `get_object_or_404` pero limitado a la empresa del usuario.
    Un objeto de otra empresa responde 404, no 403: no revelamos su existencia.
    """
    return get_object_or_404(scoped_queryset(model, user, queryset), pk=pk, **extra_filters)


def get_scoped_object_or_none(model, user, pk, *, queryset=None, **extra_filters):
    """Igual que `get_scoped_object`, pero devuelve None si `pk` es falsy."""
    if not pk:
        return None
    return get_scoped_object(model, user, pk, queryset=queryset, **extra_filters)


def resolve_model(label: str):
    """Resuelve 'app_label.Modelo' a la clase, para uso en mixins genéricos."""
    return django_apps.get_model(label)


class EmpresaScopedQuerysetMixin:
    """
    Mixin para ViewSets: filtra `queryset` por la empresa del usuario
    usando el lookup registrado en `EMPRESA_PATHS`.

    Reemplaza los `get_queryset` escritos a mano en cada app, que hoy
    repiten la misma lógica con lookups distintos (y a veces la omiten).
    """

    def get_queryset(self):
        return scoped_queryset(self.queryset.model, self.request.user, super().get_queryset())
