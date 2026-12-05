import { Controller, Param, Post, UseGuards } from "@nestjs/common";
import Stripe from "stripe";
import { JwtAuthGuard } from "../auth/jwt.guard";
import { OrdersService } from "./orders.service";

@Controller("orders")
export class RefundController {
  constructor(private readonly orders: OrdersService, private readonly stripe: Stripe) {}

  @UseGuards(JwtAuthGuard)
  @Post(":id/refund")
  async refund(@Param("id") id: string) {
    const order = await this.orders.findById(id);
    return this.stripe.refunds.create({ payment_intent: order.paymentIntentId });
  }
}
