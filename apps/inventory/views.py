from rest_framework import permissions, status, viewsets
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.scoping import (
    EmpresaScopedQuerysetMixin,
    get_scoped_object,
    get_scoped_object_or_none,
)
from apps.companies.models import Deposito
from apps.products.models import Lote, Producto

from .models import CapaCosto, MovimientoInventario, StockBalance, StockReserva, Ubicacion
from .serializers import (
    AjusteInputSerializer,
    CapaCostoSerializer,
    ConteoFisicoInputSerializer,
    EntradaInputSerializer,
    MovimientoInventarioSerializer,
    SalidaInputSerializer,
    StockBalanceSerializer,
    StockReservaSerializer,
    TransferenciaInputSerializer,
    UbicacionSerializer,
)
from .services import InventoryError, InventoryService


class UbicacionViewSet(EmpresaScopedQuerysetMixin, viewsets.ModelViewSet):
    queryset = Ubicacion.objects.select_related("deposito")
    serializer_class = UbicacionSerializer
    permission_classes = [permissions.IsAuthenticated]


class StockBalanceViewSet(EmpresaScopedQuerysetMixin, viewsets.ReadOnlyModelViewSet):
    """Saldos actuales — solo lectura: se generan exclusivamente vía InventoryService."""

    queryset = StockBalance.objects.select_related("producto", "deposito", "lote")
    serializer_class = StockBalanceSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ["producto", "deposito"]


class StockReservaViewSet(EmpresaScopedQuerysetMixin, viewsets.ReadOnlyModelViewSet):
    queryset = StockReserva.objects.select_related("producto", "deposito")
    serializer_class = StockReservaSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ["producto", "deposito", "active", "referencia_tipo"]


class CapaCostoViewSet(EmpresaScopedQuerysetMixin, viewsets.ReadOnlyModelViewSet):
    queryset = CapaCosto.objects.select_related("producto", "deposito", "lote")
    serializer_class = CapaCostoSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ["producto", "deposito"]


class MovimientoInventarioViewSet(EmpresaScopedQuerysetMixin, viewsets.ReadOnlyModelViewSet):
    """Kardex — solo lectura: todo movimiento se crea vía los endpoints de acción de abajo."""

    queryset = MovimientoInventario.objects.select_related("producto", "deposito", "lote", "usuario")
    serializer_class = MovimientoInventarioSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ["producto", "deposito", "tipo_movimiento", "lote"]


class ConsultaPaginator(PageNumberPagination):
    """
    Paginación explícita para los endpoints de consulta que no son
    ViewSets. Sin esto, el Kardex de un producto con años de movimientos
    y el inventario valorizado de un catálogo grande se serializaban
    enteros en una sola respuesta.
    """

    page_size = 100
    page_size_query_param = "page_size"
    max_page_size = 1000


def _get_producto(request, producto_id):
    return get_scoped_object(Producto, request.user, producto_id)


def _get_deposito(request, deposito_id):
    return get_scoped_object(Deposito, request.user, deposito_id)


def _get_lote(request, lote_id, producto):
    """El lote debe pertenecer al producto: si no, el Kardex quedaría cruzado."""
    return get_scoped_object_or_none(Lote, request.user, lote_id, producto=producto)


class EntradaInventarioView(APIView):
    """POST /api/inventory/movimientos/entrada/ -- registra una entrada de stock."""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        serializer = EntradaInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        producto = _get_producto(request, data["producto"])
        deposito = _get_deposito(request, data["deposito"])
        lote = _get_lote(request, data.get("lote"), producto)

        try:
            movimiento = InventoryService.registrar_entrada(
                producto=producto, deposito=deposito, cantidad=data["cantidad"],
                costo_unitario=data["costo_unitario"], moneda_costo_code=data["moneda_costo_code"],
                usuario=request.user, lote=lote, documento_tipo=data.get("documento_tipo", ""),
                documento_referencia=data.get("documento_referencia", ""),
                observaciones=data.get("observaciones", ""),
            )
        except InventoryError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(MovimientoInventarioSerializer(movimiento).data, status=status.HTTP_201_CREATED)


class SalidaInventarioView(APIView):
    """POST /api/inventory/movimientos/salida/ -- registra una salida de stock."""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        serializer = SalidaInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        producto = _get_producto(request, data["producto"])
        deposito = _get_deposito(request, data["deposito"])
        lote = _get_lote(request, data.get("lote"), producto)

        try:
            movimiento = InventoryService.registrar_salida(
                producto=producto, deposito=deposito, cantidad=data["cantidad"], usuario=request.user,
                lote=lote, documento_tipo=data.get("documento_tipo", ""),
                documento_referencia=data.get("documento_referencia", ""),
                observaciones=data.get("observaciones", ""),
            )
        except InventoryError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(MovimientoInventarioSerializer(movimiento).data, status=status.HTTP_201_CREATED)


class TransferenciaInventarioView(APIView):
    """POST /api/inventory/movimientos/transferencia/ -- mueve stock entre depósitos."""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        serializer = TransferenciaInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        producto = _get_producto(request, data["producto"])
        deposito_origen = _get_deposito(request, data["deposito_origen"])
        deposito_destino = _get_deposito(request, data["deposito_destino"])
        lote = _get_lote(request, data.get("lote"), producto)

        try:
            mov_salida, mov_entrada = InventoryService.registrar_transferencia(
                producto=producto, deposito_origen=deposito_origen, deposito_destino=deposito_destino,
                cantidad=data["cantidad"], usuario=request.user, lote=lote,
                documento_referencia=data.get("documento_referencia", ""),
                observaciones=data.get("observaciones", ""),
            )
        except InventoryError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(
            {
                "salida": MovimientoInventarioSerializer(mov_salida).data,
                "entrada": MovimientoInventarioSerializer(mov_entrada).data,
            },
            status=status.HTTP_201_CREATED,
        )


class AjusteInventarioView(APIView):
    """POST /api/inventory/movimientos/ajuste/ -- ajuste manual positivo o negativo."""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        serializer = AjusteInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        producto = _get_producto(request, data["producto"])
        deposito = _get_deposito(request, data["deposito"])
        lote = _get_lote(request, data.get("lote"), producto)

        try:
            movimiento = InventoryService.registrar_ajuste(
                producto=producto, deposito=deposito, cantidad_ajuste=data["cantidad_ajuste"],
                motivo=data["motivo"], usuario=request.user, lote=lote,
                costo_unitario_manual=data.get("costo_unitario_manual"),
                moneda_costo_code=data.get("moneda_costo_code") or None,
                documento_referencia=data.get("documento_referencia", ""),
            )
        except InventoryError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(MovimientoInventarioSerializer(movimiento).data, status=status.HTTP_201_CREATED)


class ConteoFisicoInventarioView(APIView):
    """POST /api/inventory/movimientos/conteo-fisico/ -- genera el ajuste por diferencia de conteo."""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        serializer = ConteoFisicoInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        producto = _get_producto(request, data["producto"])
        deposito = _get_deposito(request, data["deposito"])
        lote = _get_lote(request, data.get("lote"), producto)

        try:
            movimiento = InventoryService.registrar_conteo_fisico(
                producto=producto, deposito=deposito, cantidad_contada=data["cantidad_contada"],
                usuario=request.user, lote=lote, documento_referencia=data.get("documento_referencia", ""),
            )
        except InventoryError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        if movimiento is None:
            return Response({"detail": "El conteo coincide con el sistema; no se generó ajuste."}, status=status.HTTP_200_OK)

        return Response(MovimientoInventarioSerializer(movimiento).data, status=status.HTTP_201_CREATED)


class KardexView(APIView):
    """GET /api/inventory/kardex/?producto=<id>&deposito=<id>&lote=<id> -- historial completo de un producto."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        producto_id = request.query_params.get("producto")
        if not producto_id:
            return Response({"detail": "El parámetro 'producto' es obligatorio."}, status=status.HTTP_400_BAD_REQUEST)

        producto = _get_producto(request, producto_id)
        deposito = _get_deposito(request, request.query_params["deposito"]) if request.query_params.get("deposito") else None
        lote = _get_lote(request, request.query_params.get("lote"), producto)

        movimientos = InventoryService.get_kardex(producto, deposito=deposito, lote=lote)

        desde = request.query_params.get("fecha_desde")
        hasta = request.query_params.get("fecha_hasta")
        if desde:
            movimientos = movimientos.filter(fecha__date__gte=desde)
        if hasta:
            movimientos = movimientos.filter(fecha__date__lte=hasta)

        paginator = ConsultaPaginator()
        pagina = paginator.paginate_queryset(movimientos, request, view=self)
        return paginator.get_paginated_response(MovimientoInventarioSerializer(pagina, many=True).data)


class ValorizacionInventarioView(APIView):
    """GET /api/inventory/valorizacion/?deposito=<id>&categoria=<id> -- inventario valorizado."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        empresa = None if request.user.is_superuser else request.user.empresa
        deposito = _get_deposito(request, request.query_params["deposito"]) if request.query_params.get("deposito") else None

        saldos = InventoryService.get_valorizacion(empresa=empresa, deposito=deposito)

        # El total se agrega en la base sobre el queryset COMPLETO, no sobre
        # la página: es el valor del inventario, no el de la página actual.
        total_pyg = InventoryService.get_valor_total_inventario(saldos)

        paginator = ConsultaPaginator()
        pagina = paginator.paginate_queryset(saldos, request, view=self)
        respuesta = paginator.get_paginated_response(StockBalanceSerializer(pagina, many=True).data)
        respuesta.data["valor_total_pyg"] = total_pyg
        return respuesta
