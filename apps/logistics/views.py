from rest_framework import permissions, status, viewsets
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.scoping import (
    EmpresaScopedQuerysetMixin,
    get_scoped_object,
    get_scoped_object_or_none,
)

from .models import Despacho, DespachoDocumento, OrdenPacking, OrdenPicking, Ruta, Transportista, Vehiculo
from .serializers import (
    CompletarPickingInputSerializer,
    CrearDespachoInputSerializer,
    CrearPackingInputSerializer,
    DespachoSerializer,
    IniciarPickingInputSerializer,
    OrdenPackingSerializer,
    OrdenPickingSerializer,
    RegistrarEntregaInputSerializer,
    RutaSerializer,
    TransportistaSerializer,
    VehiculoSerializer,
)
from .services import LogisticsError, LogisticsService


class TransportistaViewSet(EmpresaScopedQuerysetMixin, viewsets.ModelViewSet):
    queryset = Transportista.objects.select_related("empresa")
    serializer_class = TransportistaSerializer
    permission_classes = [permissions.IsAuthenticated]


class VehiculoViewSet(EmpresaScopedQuerysetMixin, viewsets.ModelViewSet):
    queryset = Vehiculo.objects.select_related("transportista")
    serializer_class = VehiculoSerializer
    permission_classes = [permissions.IsAuthenticated]


class RutaViewSet(EmpresaScopedQuerysetMixin, viewsets.ModelViewSet):
    queryset = Ruta.objects.select_related("empresa")
    serializer_class = RutaSerializer
    permission_classes = [permissions.IsAuthenticated]


class OrdenPickingViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = OrdenPicking.objects.select_related("pedido_web", "deposito", "usuario_asignado").prefetch_related("items")
    serializer_class = OrdenPickingSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ["estado", "deposito"]

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user
        if not user.is_superuser:
            qs = qs.filter(pedido_web__empresa=user.empresa)
        return qs


class IniciarPickingView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        from apps.companies.models import Deposito
        from apps.orders.models import PedidoWeb

        serializer = IniciarPickingInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        pedido = get_scoped_object(PedidoWeb, request.user, data["pedido_web_id"])
        deposito = get_scoped_object(
            Deposito, request.user, data["deposito_id"], sucursal__empresa=pedido.empresa
        )
        usuario_asignado = None
        if data.get("usuario_asignado_id"):
            from apps.accounts.models import User

            usuario_asignado = get_scoped_object(User, request.user, data["usuario_asignado_id"])

        try:
            orden = LogisticsService.iniciar_picking(pedido, deposito, usuario_asignado)
        except LogisticsError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(OrdenPickingSerializer(orden).data, status=status.HTTP_201_CREATED)


class CompletarPickingView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, orden_picking_id):
        serializer = CompletarPickingInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        orden = get_scoped_object(OrdenPicking, request.user, orden_picking_id)
        try:
            orden = LogisticsService.completar_picking(orden, serializer.validated_data["items"], request.user)
        except LogisticsError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(OrdenPickingSerializer(orden).data)


class CrearPackingView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, orden_picking_id):
        serializer = CrearPackingInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        orden = get_scoped_object(OrdenPicking, request.user, orden_picking_id)
        try:
            packing = LogisticsService.crear_packing(
                orden, cantidad_bultos=data["cantidad_bultos"], peso_total_kg=data.get("peso_total_kg"),
                volumen_total_m3=data.get("volumen_total_m3"), usuario=request.user,
            )
        except LogisticsError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(OrdenPackingSerializer(packing).data, status=status.HTTP_201_CREATED)


class DespachoViewSet(EmpresaScopedQuerysetMixin, viewsets.ReadOnlyModelViewSet):
    queryset = Despacho.objects.select_related("empresa", "transportista", "vehiculo", "ruta", "usuario").prefetch_related("documentos")
    serializer_class = DespachoSerializer
    permission_classes = [permissions.IsAuthenticated]
    filterset_fields = ["estado", "transportista"]


class CrearDespachoView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        from apps.billing.models import DocumentoVenta
        from apps.companies.models import Empresa

        serializer = CrearDespachoInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        user = request.user
        empresa = get_scoped_object(Empresa, user, data["empresa_id"])
        transportista = get_scoped_object(
            Transportista, user, data["transportista_id"], empresa=empresa
        )
        vehiculo = get_scoped_object_or_none(
            Vehiculo, user, data.get("vehiculo_id"), transportista=transportista
        )
        ruta = get_scoped_object_or_none(Ruta, user, data.get("ruta_id"), empresa=empresa)
        documentos = list(DocumentoVenta.objects.filter(pk__in=data["documentos_venta_ids"]))

        despacho = LogisticsService.crear_despacho(
            empresa, documentos, transportista, request.user, vehiculo=vehiculo, ruta=ruta,
            conductor_nombre=data.get("conductor_nombre", ""), observaciones=data.get("observaciones", ""),
        )
        return Response(DespachoSerializer(despacho).data, status=status.HTTP_201_CREATED)


class RegistrarEntregaView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, despacho_documento_id):
        serializer = RegistrarEntregaInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        despacho_documento = get_scoped_object(DespachoDocumento, request.user, despacho_documento_id)
        resultado = LogisticsService.registrar_entrega(
            despacho_documento, estado_entrega=data["estado_entrega"], usuario=request.user,
            firma_recibido=data.get("firma_recibido", ""), observaciones=data.get("observaciones", ""),
        )
        from .serializers import DespachoDocumentoSerializer

        return Response(DespachoDocumentoSerializer(resultado).data)
