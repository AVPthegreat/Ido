import torch


def train_epoch(model, loader, optimizer, loss_fn) -> float:
    model.train()
    total_loss = torch.zeros(())
    batches = 0
    for inputs, targets in loader:
        optimizer.zero_grad()
        loss = loss_fn(model(inputs), targets)
        loss.backward()
        optimizer.step()
        total_loss += loss.detach()
        batches += 1
    epoch_loss = float(total_loss) / max(batches, 1)
    print(f"epoch loss {epoch_loss:.4f}")
    return epoch_loss
