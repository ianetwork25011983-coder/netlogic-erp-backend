from rest_framework import permissions, status, viewsets
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.scoping import EmpresaScopedQuerysetMixin, get_scoped_object
from apps.companies.models import Deposito, Empresa, PuntoVenta, Sucursal
from apps.customers.models import Cliente
from apps.pricing.models import ListaPrecio

from .models import PedidoWeb
from .serializers import (
    AccionPedidoInputSerializer,
    CrearPedidoInputSerializer,
    FacturarPedidoInputSerializer,
    PedidoWebSerializer,
    RechazarCancelarPedidoInputSerializer,
)
from .services import OrderError, OrderService


class PedidoWebViewSet(EmpresaScopedQuerysetMixin, viewsets.ReadOnlyModelViewSet):
    """Lectura: los pedidos se crean exclusivamente vía OrderService.crear_pedido()."""

    queryset = PedidoWeb.objects.select_related(
        "empresa", "sucursal", "cliente", "portal_user", "lista_precio", "cupon", "deposito_reserva", "documento_venta",
    ).prefetch_related("items", "historial_estados")
    serializer_class = PedidoWebSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ["estado", "cliente"]


class CrearPedidoWebView(APIView):
    """POST /api/orders/pedidos/crear/ -- crea el pedido, valida y reserva stock automáticamente."""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        serializer = CrearPedidoInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        user = request.user
        empresa = get_scoped_object(Empresa, user, data["empresa"])
        sucursal = get_scoped_object(Sucursal, user, data["sucursal"], empresa=empresa)
        cliente = get_scoped_object(Cliente, user, data["cliente"], empresa=empresa)
        lista_precio = get_scoped_object(ListaPrecio, user, data["lista_precio"], empresa=empresa)
        deposito_reserva = get_scoped_object(
            Deposito, user, data["deposito_reserva"], sucursal__empresa=empresa
        )

        try:
            pedido = OrderService.crear_pedido(
                empresa=empresa, sucursal=sucursal, cliente=cliente, lista_precio=lista_precio,
                deposito_reserva=deposito_reserva, items_data=data["items"],
                cupon_code=data.get("cupon_code") or None, observaciones=data.get("observaciones", ""),
            )
        except OrderError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(PedidoWebSerializer(pedido).data, status=status.HTTP_201_CREATED)


def _get_scoped_pedido(request, pedido_id):
    return get_scoped_object(PedidoWeb, request.user, pedido_id)


class AprobarPedidoView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, pedido_id):
        serializer = AccionPedidoInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        pedido = _get_scoped_pedido(request, pedido_id)
        try:
            pedido = OrderService.aprobar_pedido(pedido, request.user, nota=serializer.validated_data.get("nota", ""))
        except OrderError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(PedidoWebSerializer(pedido).data)


class RechazarPedidoView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, pedido_id):
        serializer = RechazarCancelarPedidoInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        pedido = _get_scoped_pedido(request, pedido_id)
        try:
            pedido = OrderService.rechazar_pedido(pedido, serializer.validated_data["motivo"], request.user)
        except OrderError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(PedidoWebSerializer(pedido).data)


class CancelarPedidoView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, pedido_id):
        serializer = RechazarCancelarPedidoInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        pedido = _get_scoped_pedido(request, pedido_id)
        try:
            pedido = OrderService.cancelar_pedido(pedido, serializer.validated_data["motivo"], request.user)
        except OrderError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(PedidoWebSerializer(pedido).data)


class MarcarEnPickingView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, pedido_id):
        serializer = AccionPedidoInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        pedido = _get_scoped_pedido(request, pedido_id)
        try:
            pedido = OrderService.marcar_en_picking(pedido, request.user, nota=serializer.validated_data.get("nota", ""))
        except OrderError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(PedidoWebSerializer(pedido).data)


class FacturarPedidoView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, pedido_id):
        serializer = FacturarPedidoInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        pedido = _get_scoped_pedido(request, pedido_id)
        punto_venta = get_scoped_object(
            PuntoVenta, request.user, data["punto_venta"], sucursal__empresa=pedido.empresa
        )
        try:
            pedido = OrderService.facturar_pedido(
                pedido, punto_venta=punto_venta, usuario=request.user, condicion_venta=data["condicion_venta"]
            )
        except OrderError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(PedidoWebSerializer(pedido).data)


class MarcarDespachadoView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, pedido_id):
        serializer = AccionPedidoInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        pedido = _get_scoped_pedido(request, pedido_id)
        try:
            pedido = OrderService.marcar_despachado(pedido, request.user, nota=serializer.validated_data.get("nota", ""))
        except OrderError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(PedidoWebSerializer(pedido).data)


class MarcarEntregadoView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, pedido_id):
        serializer = AccionPedidoInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        pedido = _get_scoped_pedido(request, pedido_id)
        try:
            pedido = OrderService.marcar_entregado(pedido, request.user, nota=serializer.validated_data.get("nota", ""))
        except OrderError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(PedidoWebSerializer(pedido).data)
