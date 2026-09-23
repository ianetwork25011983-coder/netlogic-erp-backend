"""
Motor de Facturación (Módulo 10).

`BillingService.emitir_documento()` es el único punto de entrada para
crear un Factura/NC/ND/Presupuesto/Remisión. Calcula subtotales e
impuesto por línea, snapshotea la tasa de cambio del día vía
`CurrencyService`, genera la numeración fiscal correlativa por punto de
venta, y si `afecta_inventario=True` llama a `InventoryService` (salida
para Factura/Remisión, entrada para Nota de Crédito que implica
devolución de mercadería).
"""
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.db.models import Sum

from apps.currencies.services import CurrencyService
from apps.inventory.services import InventoryError, InventoryService

from .models import DocumentoVenta, DocumentoVentaItem, SecuenciaDocumento

CENTS = Decimal("0.01")
PYG_QUANTUM = Decimal("1")  # el guaraní no tiene decimales


def _quantum(moneda) -> Decimal:
    """
    Paso de redondeo de una moneda: 1 para PYG (sin decimales), 0.01 para
    USD, etc. Facturar en guaraníes con dos decimales produce totales que
    no se pueden cobrar ni declarar; el redondeo tiene que seguir a
    `Currency.decimal_places`, igual que hace `CurrencyService`.
    """
    return Decimal(10) ** -moneda.decimal_places


class BillingError(Exception):
    pass


class BillingService:
    # ------------------------------------------------------------------
    # Numeración fiscal correlativa por punto de venta + tipo de documento
    # ------------------------------------------------------------------
    @staticmethod
    @transaction.atomic
    def generar_numero(punto_venta, tipo_documento):
        secuencia, _ = SecuenciaDocumento.objects.select_for_update().get_or_create(
            punto_venta=punto_venta, tipo_documento=tipo_documento
        )
        secuencia.ultimo_numero += 1
        secuencia.save(update_fields=["ultimo_numero"])
        return f"{punto_venta.establecimiento}-{punto_venta.punto_expedicion}-{secuencia.ultimo_numero:07d}"

    # ------------------------------------------------------------------
    # Cálculo de totales por línea
    # ------------------------------------------------------------------
    @staticmethod
    def _calcular_linea(cantidad, precio_unitario, descuento_porcentaje, tasa_impuesto, quantum=CENTS):
        subtotal = Decimal(cantidad) * Decimal(precio_unitario) * (1 - Decimal(descuento_porcentaje) / 100)
        impuesto = subtotal * Decimal(tasa_impuesto) / 100
        subtotal_q = subtotal.quantize(quantum, rounding=ROUND_HALF_UP)
        impuesto_q = impuesto.quantize(quantum, rounding=ROUND_HALF_UP)
        return subtotal_q, impuesto_q, subtotal_q + impuesto_q

    # ------------------------------------------------------------------
    # Emisión de documento
    # ------------------------------------------------------------------
    @classmethod
    @transaction.atomic
    def emitir_documento(
        cls, *, empresa, sucursal, punto_venta, tipo_documento, cliente, moneda_code, items_data, usuario,
        condicion_venta=DocumentoVenta.CONDICION_CONTADO, fecha_emision=None, fecha_vencimiento=None,
        documento_referencia=None, afecta_inventario=False, deposito_salida=None, observaciones="",
        descuento_global=None,
    ):
        """
        `items_data`: lista de dicts {"producto_id", "cantidad",
        "precio_unitario", "descuento_porcentaje" opcional, "impuesto_id" opcional}.
        Si `impuesto_id` no se indica, se usa el impuesto configurado en el producto.

        `descuento_global`: descuento adicional a nivel de documento (ej. el
        descuento de un cupón aplicado en Pedidos Web), restado del total
        después de impuestos. No se redistribuye entre líneas ni recalcula
        el IVA por línea — es una simplificación deliberada, documentada en el README.
        """
        import datetime

        from apps.currencies.models import Currency

        fecha_emision = fecha_emision or datetime.date.today()

        if not items_data:
            raise BillingError("El documento debe tener al menos una línea.")
        if afecta_inventario and deposito_salida is None:
            raise BillingError("Si el documento afecta inventario, debe indicar el depósito de salida.")
        if tipo_documento in (DocumentoVenta.TIPO_NOTA_CREDITO, DocumentoVenta.TIPO_NOTA_DEBITO) and documento_referencia is None:
            raise BillingError("Una Nota de Crédito/Débito debe referenciar la factura que afecta.")
        if documento_referencia is not None and documento_referencia.estado == DocumentoVenta.ESTADO_ANULADA:
            raise BillingError("No se puede referenciar un documento anulado.")
        if deposito_salida is not None and deposito_salida.sucursal.empresa_id != empresa.pk:
            raise BillingError("El depósito de salida no pertenece a la empresa emisora.")
        if cliente.empresa_id != empresa.pk:
            raise BillingError("El cliente no pertenece a la empresa emisora.")

        moneda = Currency.objects.get(code=moneda_code)
        quantum = _quantum(moneda)
        tipo_cambio_pyg = CurrencyService.get_rate(moneda_code, fecha_emision)

        # Productos e impuestos se traen en dos consultas en lugar de dos por
        # línea: una factura de 50 ítems hacía 100 SELECT dentro de la
        # transacción, con la secuencia del punto de venta ya bloqueada.
        productos = cls._cargar_productos(items_data, empresa)
        impuestos = cls._cargar_impuestos(items_data)

        numero = cls.generar_numero(punto_venta, tipo_documento)

        documento = DocumentoVenta.objects.create(
            empresa=empresa, sucursal=sucursal, punto_venta=punto_venta, tipo_documento=tipo_documento,
            numero=numero, cliente=cliente, documento_referencia=documento_referencia, moneda=moneda,
            condicion_venta=condicion_venta, estado=DocumentoVenta.ESTADO_BORRADOR,
            afecta_inventario=afecta_inventario, deposito_salida=deposito_salida,
            fecha_emision=fecha_emision, fecha_vencimiento=fecha_vencimiento,
            observaciones=observaciones, usuario=usuario, tipo_cambio_pyg=tipo_cambio_pyg,
        )

        subtotal_doc = Decimal("0")
        impuesto_doc = Decimal("0")

        es_entrada_stock = tipo_documento == DocumentoVenta.TIPO_NOTA_CREDITO
        es_salida_stock = tipo_documento in (DocumentoVenta.TIPO_FACTURA, DocumentoVenta.TIPO_REMISION)

        items_a_crear = []
        for item_data in items_data:
            producto = productos[item_data["producto_id"]]
            cantidad = Decimal(str(item_data["cantidad"]))
            precio_unitario = Decimal(str(item_data["precio_unitario"]))
            descuento = Decimal(str(item_data.get("descuento_porcentaje", 0) or 0))

            if cantidad <= 0:
                raise BillingError(f"La cantidad de {producto.codigo} debe ser mayor a cero.")
            if precio_unitario < 0:
                raise BillingError(f"El precio de {producto.codigo} no puede ser negativo.")
            if not (0 <= descuento <= 100):
                raise BillingError(f"El descuento de {producto.codigo} debe estar entre 0 y 100%.")

            impuesto_id = item_data.get("impuesto_id")
            impuesto_obj = impuestos[impuesto_id] if impuesto_id else producto.impuesto
            tasa = impuesto_obj.tasa_porcentaje if impuesto_obj else Decimal("0")

            subtotal_linea, impuesto_linea, total_linea = cls._calcular_linea(
                cantidad, precio_unitario, descuento, tasa, quantum
            )
            subtotal_doc += subtotal_linea
            impuesto_doc += impuesto_linea

            movimiento = None
            if afecta_inventario and producto.descuenta_stock:
                try:
                    if es_salida_stock:
                        movimiento = InventoryService.registrar_salida(
                            producto=producto, deposito=deposito_salida, cantidad=cantidad, usuario=usuario,
                            documento_tipo=tipo_documento, documento_referencia=numero,
                        )
                    elif es_entrada_stock:
                        balance = producto.saldos.filter(deposito=deposito_salida, lote=None).first()
                        costo_unitario_pyg = balance.costo_promedio_pyg if balance else Decimal("0")
                        movimiento = InventoryService.registrar_entrada(
                            producto=producto, deposito=deposito_salida, cantidad=cantidad,
                            costo_unitario=costo_unitario_pyg, moneda_costo_code="PYG", usuario=usuario,
                            documento_tipo=tipo_documento, documento_referencia=numero,
                        )
                except InventoryError as exc:
                    raise BillingError(str(exc)) from exc

            items_a_crear.append(DocumentoVentaItem(
                documento=documento, producto=producto, descripcion=producto.nombre,
                cantidad=cantidad, precio_unitario=precio_unitario, descuento_porcentaje=descuento,
                impuesto=impuesto_obj, tasa_impuesto_aplicada=tasa,
                subtotal_linea=subtotal_linea, impuesto_linea=impuesto_linea, total_linea=total_linea,
                movimiento_inventario=movimiento,
            ))

        DocumentoVentaItem.objects.bulk_create(items_a_crear)

        total_doc = subtotal_doc + impuesto_doc
        descuento_global = Decimal(str(descuento_global)) if descuento_global else Decimal("0")
        if descuento_global < 0:
            raise BillingError("El descuento global no puede ser negativo.")
        if descuento_global > total_doc:
            raise BillingError("El descuento global no puede superar el total del documento.")
        total_doc -= descuento_global
        total_pyg = (total_doc * tipo_cambio_pyg).quantize(PYG_QUANTUM, rounding=ROUND_HALF_UP)

        documento.subtotal = subtotal_doc
        documento.impuesto_total = impuesto_doc
        documento.descuento_global = descuento_global
        documento.total = total_doc
        documento.total_pyg = total_pyg
        documento.estado = DocumentoVenta.ESTADO_EMITIDA
        if tipo_documento == DocumentoVenta.TIPO_FACTURA:
            documento.saldo_pendiente = total_doc
        documento.save()

        if tipo_documento == DocumentoVenta.TIPO_NOTA_CREDITO:
            cls._aplicar_nota_credito_a_factura(documento)
        elif tipo_documento == DocumentoVenta.TIPO_NOTA_DEBITO:
            cls._aplicar_nota_debito_a_factura(documento)

        return documento

    # ------------------------------------------------------------------
    # Carga en lote de los catálogos referenciados por las líneas
    # ------------------------------------------------------------------
    @staticmethod
    def _cargar_productos(items_data, empresa):
        from apps.products.models import Producto

        ids = {item["producto_id"] for item in items_data}
        productos = {
            p.pk: p
            for p in Producto.objects.select_related("impuesto").filter(pk__in=ids, empresa=empresa)
        }
        faltantes = ids - productos.keys()
        if faltantes:
            raise BillingError(
                f"Producto(s) inexistente(s) o de otra empresa: {sorted(faltantes)}."
            )
        return productos

    @staticmethod
    def _cargar_impuestos(items_data):
        from apps.products.models import Impuesto

        ids = {item["impuesto_id"] for item in items_data if item.get("impuesto_id")}
        if not ids:
            return {}
        impuestos = {i.pk: i for i in Impuesto.objects.filter(pk__in=ids)}
        faltantes = ids - impuestos.keys()
        if faltantes:
            raise BillingError(f"Impuesto(s) inexistente(s): {sorted(faltantes)}.")
        return impuestos

    # ------------------------------------------------------------------
    # Impacto de NC/ND sobre el saldo de la factura que afectan
    # ------------------------------------------------------------------
    @staticmethod
    def _aplicar_nota_credito_a_factura(nota):
        """
        Una NC reduce lo que el cliente debe. Antes no tocaba
        `saldo_pendiente`, así que Tesorería seguía exigiendo el cobro del
        monto completo y la cuenta corriente del cliente quedaba inflada.
        """
        factura = DocumentoVenta.objects.select_for_update().get(pk=nota.documento_referencia_id)
        if factura.tipo_documento != DocumentoVenta.TIPO_FACTURA:
            raise BillingError("Una Nota de Crédito solo puede referenciar una Factura.")

        acreditado = (
            DocumentoVenta.objects.filter(
                documento_referencia=factura,
                tipo_documento=DocumentoVenta.TIPO_NOTA_CREDITO,
            )
            .exclude(estado=DocumentoVenta.ESTADO_ANULADA)
            .aggregate(total=Sum("total"))["total"]
            or Decimal("0")
        )
        if acreditado > factura.total:
            raise BillingError(
                f"Las notas de crédito de la factura {factura.numero} ({acreditado}) "
                f"superarían su total ({factura.total})."
            )

        factura.saldo_pendiente = max(factura.saldo_pendiente - nota.total, Decimal("0"))
        factura.save(update_fields=["saldo_pendiente"])

    @staticmethod
    def _aplicar_nota_debito_a_factura(nota):
        """Una ND aumenta lo que el cliente debe (intereses, recargos)."""
        factura = DocumentoVenta.objects.select_for_update().get(pk=nota.documento_referencia_id)
        if factura.tipo_documento != DocumentoVenta.TIPO_FACTURA:
            raise BillingError("Una Nota de Débito solo puede referenciar una Factura.")

        factura.saldo_pendiente += nota.total
        factura.save(update_fields=["saldo_pendiente"])

    # ------------------------------------------------------------------
    # Conversión Presupuesto -> Factura
    # ------------------------------------------------------------------
    @classmethod
    @transaction.atomic
    def convertir_presupuesto_a_factura(
        cls, presupuesto, *, punto_venta, usuario, afecta_inventario=True,
        deposito_salida=None, condicion_venta=DocumentoVenta.CONDICION_CONTADO,
    ):
        presupuesto = DocumentoVenta.objects.select_for_update().get(pk=presupuesto.pk)

        if presupuesto.tipo_documento != DocumentoVenta.TIPO_PRESUPUESTO:
            raise BillingError("Solo se puede convertir un documento de tipo PRESUPUESTO.")
        if presupuesto.estado == DocumentoVenta.ESTADO_ANULADA:
            raise BillingError("No se puede convertir un presupuesto anulado.")

        # Sin este control, llamar dos veces al endpoint emitía dos facturas
        # por el mismo presupuesto y descontaba el stock dos veces.
        ya_facturado = DocumentoVenta.objects.filter(
            documento_referencia=presupuesto, tipo_documento=DocumentoVenta.TIPO_FACTURA
        ).exclude(estado=DocumentoVenta.ESTADO_ANULADA).first()
        if ya_facturado is not None:
            raise BillingError(
                f"El presupuesto {presupuesto.numero} ya fue facturado con {ya_facturado.numero}."
            )

        items_data = [
            {
                "producto_id": item.producto_id,
                "cantidad": item.cantidad,
                "precio_unitario": item.precio_unitario,
                "descuento_porcentaje": item.descuento_porcentaje,
                "impuesto_id": item.impuesto_id,
            }
            for item in presupuesto.items.all()
        ]
        return cls.emitir_documento(
            empresa=presupuesto.empresa, sucursal=presupuesto.sucursal, punto_venta=punto_venta,
            tipo_documento=DocumentoVenta.TIPO_FACTURA, cliente=presupuesto.cliente,
            moneda_code=presupuesto.moneda.code, items_data=items_data, usuario=usuario,
            condicion_venta=condicion_venta, documento_referencia=presupuesto,
            afecta_inventario=afecta_inventario, deposito_salida=deposito_salida,
        )

    # ------------------------------------------------------------------
    # Anulación
    # ------------------------------------------------------------------
    @classmethod
    @transaction.atomic
    def anular_documento(cls, documento, motivo, usuario):
        documento = DocumentoVenta.objects.select_for_update().get(pk=documento.pk)
        if documento.estado == DocumentoVenta.ESTADO_ANULADA:
            raise BillingError("El documento ya está anulado.")

        cls._verificar_anulable(documento)

        if documento.afecta_inventario:
            for item in documento.items.select_related("producto").all():
                if not item.producto.descuenta_stock:
                    continue
                try:
                    if documento.tipo_documento in (DocumentoVenta.TIPO_FACTURA, DocumentoVenta.TIPO_REMISION):
                        # Se había hecho una SALIDA: para anular, se repone con una ENTRADA al mismo costo.
                        costo = item.movimiento_inventario.costo_unitario_pyg if item.movimiento_inventario else Decimal("0")
                        InventoryService.registrar_entrada(
                            producto=item.producto, deposito=documento.deposito_salida, cantidad=item.cantidad,
                            costo_unitario=costo, moneda_costo_code="PYG", usuario=usuario,
                            documento_tipo="ANULACION", documento_referencia=documento.numero,
                            observaciones=f"Reverso por anulación de {documento.numero}: {motivo}",
                        )
                    elif documento.tipo_documento == DocumentoVenta.TIPO_NOTA_CREDITO:
                        # Se había hecho una ENTRADA: para anular, se descuenta con una SALIDA.
                        InventoryService.registrar_salida(
                            producto=item.producto, deposito=documento.deposito_salida, cantidad=item.cantidad,
                            usuario=usuario, documento_tipo="ANULACION", documento_referencia=documento.numero,
                            observaciones=f"Reverso por anulación de {documento.numero}: {motivo}",
                        )
                except InventoryError as exc:
                    raise BillingError(str(exc)) from exc

        # Una NC/ND anulada tiene que devolver el saldo de la factura que
        # había modificado; si no, anular una NC dejaba al cliente debiendo
        # menos de lo que realmente debe.
        if documento.documento_referencia_id:
            if documento.tipo_documento == DocumentoVenta.TIPO_NOTA_CREDITO:
                cls._revertir_ajuste_de_saldo(documento, documento.total)
            elif documento.tipo_documento == DocumentoVenta.TIPO_NOTA_DEBITO:
                cls._revertir_ajuste_de_saldo(documento, -documento.total)

        documento.estado = DocumentoVenta.ESTADO_ANULADA
        documento.saldo_pendiente = Decimal("0")
        documento.observaciones = f"{documento.observaciones}\n[ANULADA] {motivo}".strip()
        documento.save(update_fields=["estado", "saldo_pendiente", "observaciones"])
        return documento

    # ------------------------------------------------------------------
    # Reglas de anulación
    # ------------------------------------------------------------------
    @staticmethod
    def _verificar_anulable(documento):
        """
        Una factura ya cobrada o ya acreditada no se anula: anularla dejaría
        movimientos de caja y notas de crédito apuntando a un documento
        inexistente. El camino correcto en esos casos es emitir una Nota de
        Crédito, no anular.
        """
        from apps.treasury.models import MovimientoCaja

        if documento.tipo_documento != DocumentoVenta.TIPO_FACTURA:
            return

        tiene_cobros = MovimientoCaja.objects.filter(
            referencia_tipo="DOCUMENTO_VENTA", referencia_id=str(documento.pk)
        ).exists()
        if tiene_cobros:
            raise BillingError(
                f"La factura {documento.numero} ya tiene cobros registrados: "
                f"emita una Nota de Crédito en lugar de anularla."
            )

        notas = (
            DocumentoVenta.objects.filter(documento_referencia=documento)
            .exclude(estado=DocumentoVenta.ESTADO_ANULADA)
            .exclude(pk=documento.pk)
        )
        if notas.exists():
            raise BillingError(
                f"La factura {documento.numero} tiene notas asociadas vigentes "
                f"({', '.join(notas.values_list('numero', flat=True))}): anúlelas primero."
            )

    @staticmethod
    def _revertir_ajuste_de_saldo(nota, monto):
        factura = DocumentoVenta.objects.select_for_update().get(pk=nota.documento_referencia_id)
        if factura.estado == DocumentoVenta.ESTADO_ANULADA:
            return
        factura.saldo_pendiente = max(factura.saldo_pendiente + monto, Decimal("0"))
        factura.save(update_fields=["saldo_pendiente"])
