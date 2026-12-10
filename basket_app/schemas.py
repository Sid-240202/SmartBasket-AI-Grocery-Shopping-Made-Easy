from datetime import date
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, model_validator

from basket_app.security import Role


def without_nul(value: str) -> str:
    if "\x00" in value:
        raise ValueError("Text cannot contain a null character.")
    return value


Username = Annotated[str, StringConstraints(strip_whitespace=True, to_lower=True, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{2,31}$")]
Password = Annotated[str, StringConstraints(min_length=12, max_length=256)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000), AfterValidator(without_nul)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200), AfterValidator(without_nul)]
PositiveInt = Annotated[int, Field(ge=1, le=2**31 - 1)]
Stock = Annotated[int, Field(ge=0, le=2**31 - 1)]
OrderStatus = Literal["placed", "fulfilled", "cancelled"]


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Login(Payload):
    username: Username
    password: str = Field(min_length=1, max_length=256)


class Registration(Login):
    password: Password


class AccountCreate(Registration):
    role: Role = "customer"


class AccessChange(Payload):
    role: Role | None = None
    blocked: bool | None = None
    reason: Name

    @model_validator(mode="after")
    def check_access(self) -> Self:
        if self.role is None and self.blocked is None:
            raise ValueError("Provide a role or a blocked status.")
        return self


class PasswordChange(Payload):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: Password


class Product(Payload):
    product_name: Name
    brand: Text = ""
    variant: Text = ""
    category: Text = ""
    subcategory: Text = ""
    pack_sizes: Text = ""
    keywords: Text = ""
    cross_sell: Text = ""
    stock: Stock = 0
    active: bool = True


class ProductUpdate(Payload):
    product_name: Name | None = None
    brand: Text | None = None
    variant: Text | None = None
    category: Text | None = None
    subcategory: Text | None = None
    pack_sizes: Text | None = None
    keywords: Text | None = None
    cross_sell: Text | None = None
    stock: Stock | None = None
    active: bool | None = None
    expected_stock: Stock | None = None

    @model_validator(mode="after")
    def check_changes(self) -> Self:
        changes = self.model_dump(exclude_none=True, exclude={"expected_stock"})
        if not changes:
            raise ValueError("Provide at least one product field.")
        if self.stock is not None and self.expected_stock is None:
            raise ValueError("Include expected_stock when changing stock.")
        return self


class OrderUpdate(Payload):
    status: Literal["fulfilled", "cancelled"]


class OrderLine(Payload):
    product_id: PositiveInt
    quantity: Annotated[int, Field(ge=1, le=1000)]


class Checkout(Payload):
    request_id: UUID
    items: list[OrderLine] = Field(min_length=1, max_length=50)

    @model_validator(mode="after")
    def unique_items(self) -> Self:
        if len({line.product_id for line in self.items}) != len(self.items):
            raise ValueError("Include each product once per order.")
        return self


class Record(Payload):
    member_number: PositiveInt
    purchase_date: date
    item: Name
    quantity: PositiveInt = 1


class RecordUpdate(Payload):
    member_number: PositiveInt | None = None
    purchase_date: date | None = None
    item: Name | None = None
    quantity: PositiveInt | None = None


class Question(Payload):
    question: Annotated[Text, StringConstraints(min_length=1)]
