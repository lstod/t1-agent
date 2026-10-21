FROM golang:1.25-alpine AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY . .
RUN CGO_ENABLED=0 go build -trimpath -o /out/northwind ./cmd/northwind \
 && CGO_ENABLED=0 go build -trimpath -o /out/seed ./cmd/seed

FROM build AS test
CMD ["sh", "-c", "go vet ./... && go test ./..."]

FROM alpine:3.21 AS runtime
RUN apk add --no-cache wget
COPY --from=build /out/ /usr/local/bin/
EXPOSE 8080
CMD ["northwind"]
